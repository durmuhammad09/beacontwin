"""
Background jobs, risk snapshots and alerts (2.7): every alert type, dedupe,
auto-resolve and re-raise, digests, channel failures, SMTP, webhook URL
validation, idempotent job runs, billing gates, the worker CLI and the API.

No network: Slack / Teams posts and SMTP are replaced by recording fakes.
Dates are computed when a test runs, never at import.
"""

from datetime import timedelta

import pytest
import requests

from core import alerts, jobs, notify, snapshots
from database.models import Alert, AlertNotification, JobRun, RiskSnapshot, RiskSnapshotSummary
from database.session import SessionLocal, utcnow
from tests.conftest import PASSWORD, auth_header, register, seed_company


SLACK_URL = "https://hooks.slack.com/services/T000/B000/XXXXsecretXXXX"
TEAMS_URL = "https://contoso.webhook.office.com/webhookb2/abc@def/IncomingWebhook/123/456"
WORKFLOW_URL = "https://prod-12.westus.logic.azure.com:443/workflows/abc/triggers/manual/paths/invoke?sig=s3cret"


def today():
    return utcnow().date()


def company_id(client, headers) -> int:
    return client.get("/auth/me", headers=headers).json()["company_id"]


def run_nightly(cid: int, force: bool = True) -> JobRun:
    with SessionLocal() as db:
        run = jobs.run_company(db, cid, today=today(), trigger="cli", force=force)
        db.expunge(run)
        return run


def rule(client, headers, **body) -> dict:
    body.setdefault("name", body["type"].title())
    response = client.post("/alert-rules", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def alerts_of(client, headers, **params) -> list:
    response = client.get("/alerts", headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


class FakeResponse:
    def __init__(self, status_code=200):
        self.status_code = status_code


@pytest.fixture
def posts(monkeypatch):
    """Records webhook posts (url, json, kwargs) and answers 200."""

    calls = []

    def fake_post(url, json=None, **kwargs):
        calls.append({"url": url, "json": json, **kwargs})
        return FakeResponse(200)

    monkeypatch.setattr(notify.requests, "post", fake_post)
    return calls


@pytest.fixture
def alpha(client, company_a):
    data = seed_company(client, company_a, "ALPHA")
    data["headers"] = company_a
    data["cid"] = company_id(client, company_a)
    return data


# ------------------------------------------------------------
# Snapshots
# ------------------------------------------------------------

def test_nightly_writes_snapshot_and_trend(client, alpha):
    run = run_nightly(alpha["cid"])
    assert run.status == "SUCCEEDED" and run.counts["products"] == 2

    with SessionLocal() as db:
        rows = db.query(RiskSnapshot).filter(RiskSnapshot.company_id == alpha["cid"]).all()
        network = {r.product_id: r for r in rows if r.location_id is None}
        assert set(network) == {alpha["safe"]["id"], alpha["risky"]["id"]}
        risky = network[alpha["risky"]["id"]]
        assert (risky.overall_risk, risky.action, risky.snapshot_date) == ("HIGH", "REORDER_NOW", today())
        assert risky.reorder_point > 0 and risky.coverage_days == 2.0
        # The at-risk location row is stored too, the healthy one is not.
        located = [r for r in rows if r.location_id is not None]
        assert {r.product_id for r in located} == {alpha["risky"]["id"]}

    # Re-running the day replaces it (no duplicates).
    run_nightly(alpha["cid"])

    with SessionLocal() as db:
        assert db.query(RiskSnapshot).filter(RiskSnapshot.company_id == alpha["cid"]).count() == len(rows)
        assert db.query(RiskSnapshotSummary).filter(RiskSnapshotSummary.company_id == alpha["cid"]).count() == 1

    summary = client.get("/risk-snapshots/summary", headers=alpha["headers"]).json()
    assert len(summary) == 1
    assert (summary[0]["products"], summary[0]["high_risk"], summary[0]["reorder_now"]) == (2, 1, 1)
    assert summary[0]["snapshot_date"] == today().isoformat()

    history = client.get(f"/risk-snapshots/products/{alpha['risky']['id']}", headers=alpha["headers"]).json()
    assert [h["overall_risk"] for h in history] == ["HIGH"]

    day = client.get("/risk-snapshots", headers=alpha["headers"], params={"network_only": True})
    assert day.headers["X-Snapshot-Date"] == today().isoformat()
    assert {r["product_code"] for r in day.json()} == {"ALPHA-001", "ALPHA-002"}


def test_demand_signal_and_snapshot_trend(client, alpha):
    pid = alpha["safe"]["id"]
    points = [{"date": (today() - timedelta(days=d)).isoformat(), "quantity": 30 if d <= 7 else 10}
              for d in range(1, 36)]
    client.put(f"/products/{pid}/demand-history", headers=alpha["headers"], json={"points": points})

    with SessionLocal() as db:
        recent, baseline, trend = snapshots.demand_signal(db, alpha["cid"], today())[pid]

    assert (recent, baseline, trend) == (30.0, 10.0, 3.0)


# ------------------------------------------------------------
# Alert types
# ------------------------------------------------------------

def _seed_every_condition(client, alpha):
    h = alpha["headers"]

    # Overdue purchase order (expected 3 days ago).
    po = client.post("/purchase-orders", headers=h, json={
        "product_id": alpha["safe"]["id"], "quantity": 10,
        "order_date": (today() - timedelta(days=20)).isoformat(),
        "expected_date": (today() - timedelta(days=3)).isoformat(),
    })
    assert po.status_code == 201, po.text

    # Demand spike on a product of its own.
    spiky = client.post("/products", headers=h, json={
        "product_code": "ALPHA-SPIKE", "name": "Spiky", "inventory": 100000, "daily_demand": 10, "price": 1,
        "supplier_id": alpha["fast"]["id"],
    }).json()
    points = [{"date": (today() - timedelta(days=d)).isoformat(), "quantity": 40 if d <= 7 else 10}
              for d in range(1, 36)]
    assert client.put(f"/products/{spiky['id']}/demand-history", headers=h, json={"points": points}).status_code == 200

    # A lot that will expire before it is used.
    perishable = client.post("/products", headers=h, json={
        "product_code": "ALPHA-PERISH", "name": "Perishable", "daily_demand": 1, "price": 2,
        "track_lots": True, "shelf_life_days": 3,
    }).json()
    moved = client.post("/inventory-adjustments", headers=h, json={
        "product_id": perishable["id"], "quantity": 40, "reason_code": "FOUND", "lot_code": "LOT-A",
    })
    assert moved.status_code == 201, moved.text
    return po.json(), spiky, perishable


# EXTERNAL_EVENT (3.5) needs outside events: tests/test_signals.py covers it end to end.
NIGHTLY_TYPES = tuple(t for t in alerts.ALERT_TYPES if t != "EXTERNAL_EVENT")


def test_every_alert_type_triggers(client, alpha, posts):
    po, spiky, perishable = _seed_every_condition(client, alpha)
    h = alpha["headers"]

    for alert_type in NIGHTLY_TYPES:
        rule(client, h, type=alert_type)

    run = run_nightly(alpha["cid"])
    assert run.status == "SUCCEEDED", run.error
    assert run.counts["alerts"]["rule_errors"] == 0

    found = alerts_of(client, h, status="OPEN")
    by_type = {}

    for a in found:
        by_type.setdefault(a["type"], []).append(a)

    assert set(by_type) == set(NIGHTLY_TYPES)

    stockout = {a["product_code"] for a in by_type["STOCKOUT_WITHIN_DAYS"]}
    assert "ALPHA-002" in stockout and "ALPHA-001" not in stockout and "ALPHA-SPIKE" not in stockout
    assert by_type["STOCKOUT_WITHIN_DAYS"][0]["location_code"] == "MAIN"

    assert "ALPHA-002" in {a["product_code"] for a in by_type["BELOW_REORDER_POINT"]}

    (overdue,) = by_type["PO_OVERDUE"]
    assert overdue["details"]["purchase_order_id"] == po["id"] and overdue["details"]["days_late"] == 3
    assert overdue["severity"] == "WARNING"

    (supplier,) = by_type["SUPPLIER_RELIABILITY_DROP"]
    assert supplier["supplier_name"] == "ALPHA Slow" and "85%" in supplier["message"]

    (spike,) = by_type["FORECAST_SPIKE"]
    assert spike["product_code"] == "ALPHA-SPIKE" and spike["severity"] == "CRITICAL"  # +300% >= 2 x 50%

    (lot,) = by_type["EXPIRY_RISK"]
    assert lot["product_code"] == "ALPHA-PERISH" and "LOT-A" in lot["message"]

    # In-app rules send nothing.
    assert posts == []


def test_thresholds_are_respected(client, alpha):
    h = alpha["headers"]
    rule(client, h, type="STOCKOUT_WITHIN_DAYS", threshold=1)  # risky has 2 days
    rule(client, h, type="SUPPLIER_RELIABILITY_DROP", threshold=0.8)  # slow supplier is at 85%
    run_nightly(alpha["cid"])
    assert alerts_of(client, h) == []

    for bad in ({"type": "STOCKOUT_WITHIN_DAYS", "threshold": 0}, {"type": "SUPPLIER_RELIABILITY_DROP", "threshold": 5},
                {"type": "BELOW_REORDER_POINT", "threshold": 3}, {"type": "NOT_A_TYPE"}):
        assert client.post("/alert-rules", headers=h, json={"name": "x", **bad}).status_code == 422, bad


# ------------------------------------------------------------
# Dedupe, auto-resolve, re-raise, acknowledge
# ------------------------------------------------------------

def test_two_nightly_runs_give_one_alert_and_one_notification(client, alpha, posts):
    created = rule(client, alpha["headers"], type="STOCKOUT_WITHIN_DAYS", channel="SLACK", webhook_url=SLACK_URL)

    run_nightly(alpha["cid"])
    run_nightly(alpha["cid"])

    found = alerts_of(client, alpha["headers"])
    assert len(found) == 1 and found[0]["status"] == "OPEN" and found[0]["notified_at"] is not None
    assert len(posts) == 1
    assert posts[0]["url"] == SLACK_URL and posts[0]["allow_redirects"] is False and posts[0]["timeout"]
    assert "ALPHA-002" in posts[0]["json"]["text"]

    with SessionLocal() as db:
        sent = db.query(AlertNotification).filter(AlertNotification.rule_id == created["id"]).all()
        assert [(n.status, n.kind, n.alerts_count) for n in sent] == [("SENT", "ALERTS", 1)]
        # The destination is stored as a hash, never the webhook URL.
        assert "slack" not in sent[0].destination and len(sent[0].destination) == 64

    assert client.get("/alert-rules", headers=alpha["headers"]).json()[0]["open_alerts"] == 1


def test_database_refuses_a_second_live_alert_for_the_same_subject(client, alpha):
    created = rule(client, alpha["headers"], type="STOCKOUT_WITHIN_DAYS")
    run_nightly(alpha["cid"])

    with SessionLocal() as db:
        existing = db.query(Alert).one()
        db.add(Alert(company_id=alpha["cid"], rule_id=created["id"], type=existing.type, dedupe_key=existing.dedupe_key,
                     severity="WARNING", message="dupe", status="OPEN", created_at=utcnow(), last_seen_at=utcnow(),
                     notify_attempts=0))

        with pytest.raises(Exception, match="(?i)unique"):
            db.commit()


def test_alert_resolves_when_condition_clears_and_comes_back_as_new(client, alpha, posts):
    h = alpha["headers"]
    rule(client, h, type="STOCKOUT_WITHIN_DAYS", channel="SLACK", webhook_url=SLACK_URL)
    run_nightly(alpha["cid"])
    (first,) = alerts_of(client, h)

    client.put("/inventory-levels", headers=h, json={
        "product_id": alpha["risky"]["id"], "on_hand": 10000, "reason_code": "CORRECTION",
    })
    run_nightly(alpha["cid"])
    (resolved,) = alerts_of(client, h)
    assert (resolved["id"], resolved["status"], resolved["resolution"]) == (first["id"], "RESOLVED", "AUTO")

    client.put("/inventory-levels", headers=h, json={
        "product_id": alpha["risky"]["id"], "on_hand": 10, "reason_code": "CORRECTION",
    })
    run_nightly(alpha["cid"])
    live = alerts_of(client, h, status="OPEN")
    assert len(live) == 1 and live[0]["id"] != first["id"]
    assert len(posts) == 2  # the new alert is notified again


def test_acknowledge_and_resolve(client, alpha, posts):
    h = alpha["headers"]
    rule(client, h, type="STOCKOUT_WITHIN_DAYS", channel="SLACK", webhook_url=SLACK_URL)
    rule(client, h, type="SUPPLIER_RELIABILITY_DROP", channel="SLACK", webhook_url=SLACK_URL)

    viewer = _member(client, h, "viewer@alpha.example.com", "VIEWER")
    run_nightly(alpha["cid"])
    stockout = alerts_of(client, h, type="STOCKOUT_WITHIN_DAYS")[0]
    supplier = alerts_of(client, h, type="SUPPLIER_RELIABILITY_DROP")[0]

    # Viewers read the inbox but cannot act on it.
    assert len(alerts_of(client, viewer)) == 2
    assert client.post(f"/alerts/{stockout['id']}/acknowledge", headers=viewer).status_code == 403
    assert client.post(f"/alerts/{stockout['id']}/resolve", headers=viewer).status_code == 403

    acked = client.post(f"/alerts/{stockout['id']}/acknowledge", headers=h).json()
    assert acked["status"] == "ACKNOWLEDGED" and acked["acknowledged_by"] is not None
    assert client.post(f"/alerts/{stockout['id']}/acknowledge", headers=h).json()["status"] == "ACKNOWLEDGED"

    # Acknowledged alerts stay live (no duplicate on the next run)...
    run_nightly(alpha["cid"])
    assert len(alerts_of(client, h, type="STOCKOUT_WITHIN_DAYS")) == 1
    assert len(alerts_of(client, h, status="LIVE")) == 2

    # ...resolving by hand while the condition holds raises a new one next night.
    done = client.post(f"/alerts/{supplier['id']}/resolve", headers=h).json()
    assert (done["status"], done["resolution"]) == ("RESOLVED", "USER")
    assert client.post(f"/alerts/{supplier['id']}/acknowledge", headers=h).status_code == 409
    assert client.post(f"/alerts/{supplier['id']}/resolve", headers=h).status_code == 200

    run_nightly(alpha["cid"])
    again = alerts_of(client, h, type="SUPPLIER_RELIABILITY_DROP", status="OPEN")
    assert len(again) == 1 and again[0]["id"] != supplier["id"]

    assert client.get("/alerts/999999", headers=h).status_code == 404


def test_disabling_a_rule_resolves_its_alerts(client, alpha):
    h = alpha["headers"]
    created = rule(client, h, type="STOCKOUT_WITHIN_DAYS")
    run_nightly(alpha["cid"])

    patched = client.patch(f"/alert-rules/{created['id']}", headers=h, json={"is_active": False})
    assert patched.status_code == 200 and patched.json()["open_alerts"] == 0
    assert alerts_of(client, h)[0]["resolution"] == "RULE_DISABLED"

    run_nightly(alpha["cid"])
    assert alerts_of(client, h, status="LIVE") == []

    assert client.delete(f"/alert-rules/{created['id']}", headers=h).status_code == 204
    assert alerts_of(client, h) == []
    assert client.get(f"/alert-rules/{created['id']}", headers=h).status_code == 404


# ------------------------------------------------------------
# Digest
# ------------------------------------------------------------

def test_daily_digest_is_one_message_per_destination_per_day(client, alpha, posts):
    h = alpha["headers"]
    rule(client, h, type="STOCKOUT_WITHIN_DAYS", channel="SLACK", webhook_url=SLACK_URL, digest=True)
    rule(client, h, type="SUPPLIER_RELIABILITY_DROP", channel="SLACK", webhook_url=SLACK_URL, digest=True)
    rule(client, h, type="BELOW_REORDER_POINT", channel="TEAMS", webhook_url=TEAMS_URL, digest=True)

    run_nightly(alpha["cid"])
    assert len(posts) == 2  # one per destination
    slack = next(p for p in posts if p["url"] == SLACK_URL)
    assert "Daily alert digest" in slack["json"]["text"] and "2 new alert(s)" in slack["json"]["text"]
    teams = next(p for p in posts if p["url"] == TEAMS_URL)
    assert teams["json"]["@type"] == "MessageCard"

    # A new alert later the same day waits for tomorrow's digest.
    client.patch("/products/{}".format(alpha["safe"]["id"]), headers=h, json={"daily_demand": 500})
    run_nightly(alpha["cid"])
    assert len(posts) == 2

    with SessionLocal() as db:
        digests = db.query(AlertNotification).filter(AlertNotification.kind == "DIGEST").all()
        assert len(digests) == 2 and {d.digest_date for d in digests} == {today()}
        assert all(d.status == "SENT" for d in digests)
        waiting = db.query(Alert).filter(Alert.notified_at.is_(None), Alert.status == "OPEN").count()

    assert waiting >= 1


# ------------------------------------------------------------
# Channel failures and SMTP
# ------------------------------------------------------------

def test_channel_failures_are_recorded_and_the_job_continues(client, alpha, monkeypatch):
    h = alpha["headers"]

    def failing_post(url, json=None, **kwargs):
        if "slack" in url:
            raise requests.ConnectionError("cannot connect to " + url)
        return FakeResponse(500)

    monkeypatch.setattr(notify.requests, "post", failing_post)
    monkeypatch.delenv("SMTP_HOST", raising=False)

    slack = rule(client, h, type="STOCKOUT_WITHIN_DAYS", channel="SLACK", webhook_url=SLACK_URL)
    teams = rule(client, h, type="BELOW_REORDER_POINT", channel="TEAMS", webhook_url=WORKFLOW_URL)
    email = rule(client, h, type="SUPPLIER_RELIABILITY_DROP", channel="EMAIL", recipients=["owner@alpha.example.com"])

    run = run_nightly(alpha["cid"])
    assert run.status == "SUCCEEDED"
    assert run.counts["notifications"] == {"sent": 0, "failed": 2, "skipped": 1}

    with SessionLocal() as db:
        rows = {n.rule_id: n for n in db.query(AlertNotification)}
        assert (rows[slack["id"]].status, rows[slack["id"]].error) == ("FAILED", "ConnectionError")
        assert (rows[teams["id"]].status, rows[teams["id"]].error) == ("FAILED", "HTTP 500")
        assert (rows[email["id"]].status, rows[email["id"]].error) == ("SKIPPED", "SMTP is not configured")
        # No URL or address ever lands in an error.
        assert all("http" not in (n.error or "") and "@" not in (n.error or "") for n in rows.values())
        assert db.query(RiskSnapshot).count() > 0  # the snapshot was still written

    # Failed sends are retried on later runs, up to MAX_NOTIFY_ATTEMPTS.
    for _ in range(alerts.MAX_NOTIFY_ATTEMPTS + 1):
        run_nightly(alpha["cid"])

    with SessionLocal() as db:
        slack_alert = db.query(Alert).filter(Alert.rule_id == slack["id"]).one()
        assert slack_alert.notify_attempts == alerts.MAX_NOTIFY_ATTEMPTS
        tries = db.query(AlertNotification).filter(AlertNotification.rule_id == slack["id"]).count()
        assert tries == alerts.MAX_NOTIFY_ATTEMPTS


def test_teams_workflow_gets_an_adaptive_card(client, alpha, posts):
    rule(client, alpha["headers"], type="STOCKOUT_WITHIN_DAYS", channel="TEAMS", webhook_url=WORKFLOW_URL)
    run_nightly(alpha["cid"])
    card = posts[0]["json"]["attachments"][0]
    assert card["contentType"] == "application/vnd.microsoft.card.adaptive"
    assert any("ALPHA-002" in block["text"] for block in card["content"]["body"])


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.log = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        self.log.append("starttls")

    def login(self, user, password):
        self.log.append(("login", user))

    def send_message(self, message):
        FakeSMTP.sent.append({"message": message, "log": list(self.log), "host": self.host, "port": self.port,
                              "timeout": self.timeout})


def test_email_goes_through_smtp_with_starttls(client, alpha, monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    for name, value in {"SMTP_HOST": "smtp.example.com", "SMTP_PORT": "2525", "SMTP_USERNAME": "mailer",
                        "SMTP_PASSWORD": "pw", "SMTP_FROM": "alerts@example.com", "SMTP_STARTTLS": "true"}.items():
        monkeypatch.setenv(name, value)

    rule(client, alpha["headers"], type="STOCKOUT_WITHIN_DAYS", channel="EMAIL",
         recipients=["Owner@Alpha.example.com", "planning@alpha.example.com"])
    run = run_nightly(alpha["cid"])
    assert run.counts["notifications"]["sent"] == 1

    (sent,) = FakeSMTP.sent
    assert (sent["host"], sent["port"], sent["timeout"]) == ("smtp.example.com", 2525, notify.SMTP_TIMEOUT)
    assert sent["log"] == ["starttls", ("login", "mailer")]
    message = sent["message"]
    assert message["From"] == "alerts@example.com"
    assert message["Bcc"] == "owner@alpha.example.com, planning@alpha.example.com"
    assert "ALPHA-002" in message.get_content()

    # A failing server is recorded, not raised.
    def broken(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(notify.smtplib, "SMTP", broken)
    client.put("/inventory-levels", headers=alpha["headers"], json={
        "product_id": alpha["safe"]["id"], "on_hand": 1, "reason_code": "CORRECTION",
    })
    run = run_nightly(alpha["cid"])
    assert run.status == "SUCCEEDED" and run.counts["notifications"]["failed"] == 1


def test_email_recipients_must_belong_to_the_company(client, alpha):
    h = alpha["headers"]
    base = {"name": "mail", "type": "PO_OVERDUE", "channel": "EMAIL"}

    for recipients in (["someone@gmail.com"], ["not-an-email"], [], ["a@alpha.example.com"] * 21):
        response = client.post("/alert-rules", headers=h, json={**base, "recipients": recipients})
        assert response.status_code == 422, recipients
        assert "gmail" not in response.text

    ok = client.post("/alert-rules", headers=h, json={**base, "recipients": ["team@alpha.example.com"]})
    assert ok.status_code == 201 and ok.json()["recipients"] == ["team@alpha.example.com"]

    # Another company's user is not a valid recipient.
    register(client, "Gamma", "owner@gamma.example.com")
    response = client.post("/alert-rules", headers=h, json={**base, "recipients": ["owner@gamma.example.com"]})
    assert response.status_code == 422


# ------------------------------------------------------------
# Webhook URLs
# ------------------------------------------------------------

@pytest.mark.parametrize("channel, url", [
    ("SLACK", SLACK_URL),
    ("TEAMS", TEAMS_URL),
    ("TEAMS", WORKFLOW_URL),
    ("TEAMS", "https://outlook.office.com/webhook/abc"),
    ("TEAMS", "https://default1234.ab.environment.api.powerplatform.com:443/powerautomate/automations/direct/x"),
])
def test_webhook_urls_accepted(channel, url):
    assert notify.validate_webhook_url(channel, url) == url


@pytest.mark.parametrize("channel, url", [
    ("SLACK", "http://hooks.slack.com/services/T/B/X"),  # not https
    ("SLACK", "https://hooks.slack.com.evil.com/services/T/B/X"),
    ("SLACK", "https://evil.com/hooks.slack.com/services/T/B/X"),
    ("SLACK", "https://user:pw@hooks.slack.com/services/T/B/X"),
    ("SLACK", "https://hooks.slack.com:8443/services/T/B/X"),
    ("SLACK", "https://hooks.slack.com/api/other"),
    ("SLACK", TEAMS_URL),  # a Teams URL on a Slack rule
    ("TEAMS", SLACK_URL),
    ("TEAMS", "https://webhook.office.com.attacker.net/x"),
    ("TEAMS", "https://169.254.169.254/latest/meta-data"),
    ("TEAMS", "https://localhost/x"),
    ("SLACK", ""),
    ("SLACK", "https://hooks.slack.com/services/" + "x" * 1000),
])
def test_webhook_urls_refused(channel, url):
    with pytest.raises(ValueError):
        notify.validate_webhook_url(channel, url)


def test_webhook_url_is_masked_and_never_returned(client, alpha):
    h = alpha["headers"]
    created = rule(client, h, type="PO_OVERDUE", channel="SLACK", webhook_url=SLACK_URL)
    assert created["webhook_url_masked"] == "https://hooks.slack.com/…XXXX"
    assert "webhook_url" not in created

    for path in ("/alert-rules", f"/alert-rules/{created['id']}"):
        assert "secret" not in client.get(path, headers=h).text

    # Renaming keeps the URL; switching channel without a new URL is refused.
    renamed = client.patch(f"/alert-rules/{created['id']}", headers=h, json={"name": "Late POs"})
    assert renamed.status_code == 200 and renamed.json()["webhook_url_masked"] == created["webhook_url_masked"]
    assert client.patch(f"/alert-rules/{created['id']}", headers=h, json={"channel": "TEAMS"}).status_code == 422
    moved = client.patch(f"/alert-rules/{created['id']}", headers=h, json={"channel": "TEAMS", "webhook_url": TEAMS_URL})
    assert moved.json()["webhook_url_masked"].startswith("https://contoso.webhook.office.com/")

    bad = client.post("/alert-rules", headers=h, json={
        "name": "x", "type": "PO_OVERDUE", "channel": "SLACK", "webhook_url": "https://evil.example.com/hook",
    })
    assert bad.status_code == 422 and "evil" not in bad.text


def test_send_test_message(client, alpha, posts):
    h = alpha["headers"]
    created = rule(client, h, type="PO_OVERDUE", channel="SLACK", webhook_url=SLACK_URL)
    result = client.post(f"/alert-rules/{created['id']}/test", headers=h)
    assert result.json() == {"status": "SENT", "error": None}
    assert "Test alert" in posts[0]["json"]["text"]

    inapp = rule(client, h, type="PO_OVERDUE")
    assert client.post(f"/alert-rules/{inapp['id']}/test", headers=h).status_code == 409


# ------------------------------------------------------------
# Job runs: idempotency and concurrency
# ------------------------------------------------------------

def test_a_run_cannot_run_twice_at_once_or_be_repeated(client, alpha, monkeypatch):
    cid, key = alpha["cid"], jobs.run_key_for(today())

    with SessionLocal() as first, SessionLocal() as second:
        run = jobs.claim(first, cid, jobs.NIGHTLY, key)
        assert run.status == "RUNNING"

        with pytest.raises(jobs.JobBusy):
            jobs.claim(second, cid, jobs.NIGHTLY, key)

        with pytest.raises(jobs.JobBusy):  # forcing does not break into a running run
            jobs.claim(second, cid, jobs.NIGHTLY, key, force=True)

        jobs.finish(first, run.id, "SUCCEEDED", {})

        with pytest.raises(jobs.JobDone):
            jobs.claim(second, cid, jobs.NIGHTLY, key)

        again = jobs.claim(second, cid, jobs.NIGHTLY, key, force=True)
        assert (again.id, again.attempts, again.status) == (run.id, 2, "RUNNING")

        # A worker that died: its RUNNING row is taken over once stale.
        second.query(JobRun).filter(JobRun.id == run.id).update(
            {JobRun.started_at: utcnow() - timedelta(minutes=jobs.stale_minutes() + 1)}
        )
        second.commit()
        taken = jobs.claim(first, cid, jobs.NIGHTLY, key)
        assert (taken.id, taken.attempts) == (run.id, 3)

        # A failed run is retried without force.
        jobs.finish(first, run.id, "FAILED", error="RuntimeError")
        assert jobs.claim(second, cid, jobs.NIGHTLY, key).attempts == 4

    # The API refuses to start while it runs.
    monkeypatch.setenv("JOB_API_COOLDOWN_SECONDS", "0")
    response = client.post("/jobs/run", headers=alpha["headers"], json={})
    assert response.status_code == 409


def test_failed_company_does_not_stop_the_sweep_and_is_retried(client, alpha, company_b, monkeypatch):
    beta = company_id(client, company_b)
    original = snapshots.analyse

    def flaky(db, cid, day=None):
        if cid == alpha["cid"]:
            raise RuntimeError("boom with secret data")
        return original(db, cid, day)

    monkeypatch.setattr(snapshots, "analyse", flaky)
    result = jobs.run_all(SessionLocal, today=today())
    assert (result["status"], result["succeeded"], result["failed"]) == ("SUCCEEDED", 1, 1)

    with SessionLocal() as db:
        runs = {r.company_id: r for r in db.query(JobRun)}
        assert runs[alpha["cid"]].status == "FAILED" and runs[alpha["cid"]].error == "RuntimeError"
        assert runs[beta].status == "SUCCEEDED"
        assert runs[None].status == "SUCCEEDED"

    # The sweep is done for the day; only the failed company is retried.
    assert jobs.run_all(SessionLocal, today=today())["status"] == "ALREADY_DONE"
    monkeypatch.setattr(snapshots, "analyse", original)
    assert jobs.retry_failed(SessionLocal, today=today()) == 1

    with SessionLocal() as db:
        retried = db.query(JobRun).filter(JobRun.company_id == alpha["cid"]).one()
        assert (retried.status, retried.attempts, retried.trigger) == ("SUCCEEDED", 2, "retry")


def test_api_run_now_and_cooldown(client, alpha, monkeypatch):
    h = alpha["headers"]
    rule(client, h, type="STOCKOUT_WITHIN_DAYS")

    response = client.post("/jobs/run", headers=h, json={"job": "nightly"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["trigger"], body["run_key"]) == ("SUCCEEDED", "api", today().isoformat())
    assert body["counts"]["alerts"]["created"] == 1

    # Rate limited per company.
    again = client.post("/jobs/run", headers=h, json={})
    assert again.status_code == 429

    monkeypatch.setenv("JOB_API_COOLDOWN_SECONDS", "0")
    assert client.post("/jobs/run", headers=h, json={}).json()["attempts"] == 2

    runs = client.get("/jobs/runs", headers=h).json()
    assert len(runs) == 1 and runs[0]["attempts"] == 2

    viewer = _member(client, h, "viewer2@alpha.example.com", "VIEWER")
    assert client.post("/jobs/run", headers=viewer, json={}).status_code == 403
    assert client.get("/jobs/runs", headers=viewer).status_code == 200


def test_worker_cli_and_schedule(client, alpha, capsys):
    import worker

    assert worker.main(["run-once", "--job", "nightly", "--company", str(alpha["cid"])]) == 0
    assert worker.main(["run-once", "--job", "nightly", "--company", str(alpha["cid"])]) == 0
    assert "already done" in capsys.readouterr().out
    assert worker.main(["run-once", "--company", "999999"]) == 1
    assert worker.main(["run-once"]) == 0  # the sweep (alpha is done, so skipped)

    noon = utcnow().replace(hour=12, minute=0)
    assert worker.is_due(noon, 2, 0) and not worker.is_due(noon.replace(hour=1), 2, 0)
    worker.tick(noon, {"hour": 2, "minute": 0, "poll": 60})  # already done: a no-op

    with SessionLocal() as db:
        assert db.query(JobRun).filter(JobRun.company_id == alpha["cid"]).one().attempts == 1


def test_bad_worker_settings_stop_startup(monkeypatch):
    import worker

    monkeypatch.setenv("NIGHTLY_JOB_HOUR_UTC", "25")

    with pytest.raises(RuntimeError, match="NIGHTLY_JOB_HOUR_UTC"):
        worker.schedule()


# ------------------------------------------------------------
# Billing
# ------------------------------------------------------------

def test_billing_gates_channels_and_read_only_skips_notifications(client, alpha, posts, monkeypatch):
    from core import billing
    from database.models import Subscription

    h = alpha["headers"]
    slack = rule(client, h, type="STOCKOUT_WITHIN_DAYS", channel="SLACK", webhook_url=SLACK_URL)

    monkeypatch.setattr(billing, "enabled", lambda: True)

    with SessionLocal() as db:
        db.query(Subscription).filter(Subscription.company_id == alpha["cid"]).update({"plan_code": "STARTER"})
        db.commit()

    # STARTER has no integrations: outbound channels are refused (402), in-app rules are fine.
    refused = client.post("/alert-rules", headers=h, json={
        "name": "x", "type": "PO_OVERDUE", "channel": "SLACK", "webhook_url": SLACK_URL,
    })
    assert refused.status_code == 402
    assert client.post("/alert-rules", headers=h, json={"name": "y", "type": "PO_OVERDUE"}).status_code == 201
    # ...and an existing rule can still be renamed or switched off.
    assert client.patch(f"/alert-rules/{slack['id']}", headers=h, json={"name": "renamed"}).status_code == 200

    run = run_nightly(alpha["cid"])
    assert run.counts["notifications"]["reason"] == "plan" and posts == []

    # Read-only (subscription ended): the snapshot and inbox still update, nothing is sent.
    with SessionLocal() as db:
        db.query(Subscription).filter(Subscription.company_id == alpha["cid"]).update(
            {"plan_code": "GROWTH", "status": "expired"}
        )
        db.commit()

    run = run_nightly(alpha["cid"])
    assert run.status == "SUCCEEDED" and run.counts["notifications"]["reason"] == "read_only" and posts == []
    assert len(alerts_of(client, h, status="OPEN")) == 1


# ------------------------------------------------------------
# Assistant
# ------------------------------------------------------------

def test_assistant_lists_open_alerts(client, alpha):
    h = alpha["headers"]
    rule(client, h, type="STOCKOUT_WITHIN_DAYS")
    run_nightly(alpha["cid"])

    result = client.post("/multi-agent", headers=h, json={"query": "what alerts are open?"}).json()["result"]
    assert result["intent"] == "alerts"
    assert "1 open alert" in result["response"] and "ALPHA-002" in result["response"]


# ------------------------------------------------------------
# helpers
# ------------------------------------------------------------

def _member(client, owner, email, role):
    response = client.post("/users", headers=owner, json={"email": email, "password": PASSWORD, "role": role})
    assert response.status_code == 201, response.text
    return auth_header(client.post("/auth/login", json={"email": email, "password": PASSWORD}).json())

