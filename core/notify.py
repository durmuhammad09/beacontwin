"""
Outbound alert channels: email (SMTP), Slack and Microsoft Teams incoming
webhooks.

Rules
- Webhook URLs are credentials. They must be https, on an allowlisted host
  (Slack: hooks.slack.com; Teams: *.webhook.office.com, outlook.office.com,
  *.logic.azure.com and *.api.powerplatform.com for Teams Workflows), are
  re-checked before every send, are never returned in full (mask_url) and
  never logged.
- Every send has a timeout and follows no redirects. A failure raises
  DeliveryError with a short reason (exception class or HTTP status) that
  is safe to store: never the URL, an address or a response body.
- SMTP settings come from the environment (SMTP_*); without SMTP_HOST,
  email is "not configured" and skipped (recorded, not an error).
"""

import hashlib
import os
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from typing import List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import requests


TIMEOUT = (5, 10)  # seconds: connect, read
SMTP_TIMEOUT = 15
MAX_URL_LENGTH = 1000

SLACK_HOSTS = ("hooks.slack.com",)
TEAMS_HOSTS = ("outlook.office.com",)
TEAMS_HOST_SUFFIXES = (".webhook.office.com", ".logic.azure.com", ".api.powerplatform.com")
# Teams Workflows (Power Automate) expect an Adaptive Card; classic connectors a MessageCard.
WORKFLOW_HOST_SUFFIXES = (".logic.azure.com", ".api.powerplatform.com")


class DeliveryError(Exception):
    """A channel could not deliver. str(exc) is safe to store and show."""


class NotConfigured(Exception):
    """The channel is not set up on this installation (e.g. no SMTP_HOST)."""


# ============================================================
# WEBHOOK URLS
# ============================================================

def _host_allowed(channel: str, host: str) -> bool:
    if channel == "SLACK":
        return host in SLACK_HOSTS

    if channel == "TEAMS":
        return host in TEAMS_HOSTS or host.endswith(TEAMS_HOST_SUFFIXES)

    return False


def validate_webhook_url(channel: str, url: str) -> str:
    """The URL if it is an acceptable incoming webhook for the channel; ValueError otherwise."""

    label = "Slack" if channel == "SLACK" else "Microsoft Teams"

    if not isinstance(url, str) or not url.strip() or len(url.strip()) > MAX_URL_LENGTH:
        raise ValueError(f"A {label} incoming webhook URL (up to {MAX_URL_LENGTH} characters) is required.")

    url = url.strip()

    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        raise ValueError(f"The {label} webhook URL is not a valid URL.") from None

    host = (parsed.hostname or "").lower()

    if parsed.scheme != "https" or not host or parsed.username or parsed.password or port not in (None, 443):
        raise ValueError(f"The {label} webhook URL must be a plain https:// URL.")

    if any(ch.isspace() for ch in url) or not _host_allowed(channel, host):
        hosts = "hooks.slack.com" if channel == "SLACK" else (
            "*.webhook.office.com, outlook.office.com, *.logic.azure.com or *.api.powerplatform.com"
        )
        raise ValueError(f"The {label} webhook URL must be on {hosts}.")

    if channel == "SLACK" and not parsed.path.startswith("/services/"):
        raise ValueError("A Slack incoming webhook URL looks like https://hooks.slack.com/services/...")

    return url


def mask_url(url: Optional[str]) -> Optional[str]:
    """https://hooks.slack.com/…a1b2: enough to recognise a webhook, useless to call it."""

    if not url:
        return None

    host = (urlparse(url).hostname or "?").lower()
    return f"https://{host}/…{url[-4:]}"


def destination_key(channel: str, recipients: Optional[Sequence[str]], webhook_url: Optional[str]) -> str:
    """A stable hash of a destination, to group and deduplicate digests without storing it."""

    if channel == "EMAIL":
        raw = "EMAIL:" + ",".join(sorted(r.lower() for r in recipients or []))
    else:
        raw = f"{channel}:{webhook_url or ''}"

    return hashlib.sha256(raw.encode()).hexdigest()


# ============================================================
# MESSAGES
# ============================================================

@dataclass
class Message:
    subject: str
    lines: List[str]  # one line per alert
    footer: str = ""

    def text(self) -> str:
        body = "\n".join(f"- {line}" for line in self.lines)
        return f"{self.subject}\n\n{body}" + (f"\n\n{self.footer}" if self.footer else "")


def _slack_escape(text: str) -> str:
    # Slack control characters: product names cannot ping @channel or forge links.
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_payload(message: Message) -> dict:
    text = _slack_escape(message.subject) + "\n" + "\n".join(f"• {_slack_escape(line)}" for line in message.lines)

    if message.footer:
        text += "\n_" + _slack_escape(message.footer) + "_"

    return {"text": text}


def teams_payload(message: Message, url: str) -> dict:
    host = (urlparse(url).hostname or "").lower()

    if host.endswith(WORKFLOW_HOST_SUFFIXES):
        body = [{"type": "TextBlock", "text": message.subject, "weight": "Bolder", "wrap": True}]
        body += [{"type": "TextBlock", "text": f"- {line}", "wrap": True, "spacing": "None"} for line in message.lines]

        if message.footer:
            body.append({"type": "TextBlock", "text": message.footer, "isSubtle": True, "wrap": True})

        return {
            "type": "message",
            "attachments": [{
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": {
                    "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                    "type": "AdaptiveCard", "version": "1.4", "body": body,
                },
            }],
        }

    return {
        "@type": "MessageCard",
        "@context": "https://schema.org/extensions",
        "summary": message.subject,
        "title": message.subject,
        "text": "\n\n".join(f"- {line}" for line in message.lines) + (f"\n\n{message.footer}" if message.footer else ""),
    }


# ============================================================
# SENDING
# ============================================================

def post_webhook(channel: str, url: str, message: Message) -> None:
    url = validate_webhook_url(channel, url)  # stored rows are re-checked (raises ValueError)
    payload = slack_payload(message) if channel == "SLACK" else teams_payload(message, url)

    try:
        response = requests.post(url, json=payload, timeout=TIMEOUT, allow_redirects=False)
    except requests.RequestException as exc:
        raise DeliveryError(type(exc).__name__) from None

    if not 200 <= response.status_code < 300:
        raise DeliveryError(f"HTTP {response.status_code}")


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    username: Optional[str]
    password: Optional[str]
    sender: str
    starttls: bool
    use_ssl: bool


def _flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() == "true"


def smtp_config() -> Optional[SmtpConfig]:
    """None when SMTP_HOST is not set (email not configured)."""

    host = os.getenv("SMTP_HOST", "").strip()

    if not host:
        return None

    try:
        port = int(os.getenv("SMTP_PORT", "587"))
    except ValueError:
        raise NotConfigured("SMTP_PORT is not a number") from None

    sender = os.getenv("SMTP_FROM", "").strip()

    if not sender:
        raise NotConfigured("SMTP_FROM is not set")

    return SmtpConfig(
        host=host,
        port=port,
        username=os.getenv("SMTP_USERNAME", "").strip() or None,
        password=os.getenv("SMTP_PASSWORD") or None,
        sender=sender,
        starttls=_flag("SMTP_STARTTLS", "true"),
        use_ssl=_flag("SMTP_SSL", "false"),
    )


def send_email(
    recipients: Sequence[str], message: Message, attachments: Sequence[Tuple[str, bytes, str]] = (),
) -> None:
    """Email to recipients (Bcc). attachments: (file name, content, "type/subtype") - 3.8: the ROI summary PDF."""

    config = smtp_config()

    if config is None:
        raise NotConfigured("SMTP is not configured")

    if not recipients:
        raise DeliveryError("No recipients")

    email = EmailMessage()
    email["Subject"] = message.subject[:200]
    email["From"] = config.sender
    # Recipients are colleagues in the same company; Bcc keeps lists private anyway.
    email["To"] = config.sender
    email["Bcc"] = ", ".join(recipients)
    email.set_content(message.text())

    for filename, data, mime in attachments:
        maintype, _, subtype = mime.partition("/")
        email.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)

    try:
        context = ssl.create_default_context()

        if config.use_ssl:
            smtp = smtplib.SMTP_SSL(config.host, config.port, timeout=SMTP_TIMEOUT, context=context)
        else:
            smtp = smtplib.SMTP(config.host, config.port, timeout=SMTP_TIMEOUT)

        with smtp:
            if config.starttls and not config.use_ssl:
                smtp.starttls(context=context)

            if config.username:
                smtp.login(config.username, config.password or "")

            smtp.send_message(email)
    except (smtplib.SMTPException, OSError) as exc:
        raise DeliveryError(type(exc).__name__) from None
