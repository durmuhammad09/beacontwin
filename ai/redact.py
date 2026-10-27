"""
PII redaction for everything sent to an LLM (and for logged prompts).

Business data is allowed: product, supplier, location and lot names and
codes, quantities, money, dates. Supplier names are company names, needed
for useful answers ("reorder from X"); a sole trader's supplier name is the
one person name that can still pass (documented in the README).

Removed
- fields about people or their devices, anywhere in the facts: emails,
  user ids, created_by, names of users, notes and free-text comments,
  IP addresses, user agents, contact details, and ledger reference ids (an
  order reference can carry a customer's name)
- in every remaining text (facts and the question): email addresses, IPv4 /
  IPv6 addresses and phone numbers written with a + or separators
"""

import re


DROPPED_KEYS = {
    "email", "emails", "user_email", "owner_email",
    "user_id", "created_by", "updated_by", "changed_by",
    "full_name", "first_name", "last_name", "user_name", "username", "contact", "contact_name",
    "contact_email", "contact_phone", "phone", "telephone", "mobile", "address", "street",
    "ip", "ip_address", "user_agent",
    "note", "notes", "comment", "comments", "details",
    "reference_id",
}

EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
IPV4 = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")
# Full form, or compressed with "::" (times such as 10:30:00 never match).
IPV6 = re.compile(
    r"\b(?:[0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]{1,4}\b"
    r"|(?:\b[0-9A-Fa-f]{1,4})?(?::[0-9A-Fa-f]{1,4}){0,6}::(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4}){0,6}\b)?"
)
# +44 20 7946 0958, (416) 555-0199, 416-555-0199, 416.555.0199 (not plain numbers or ISO dates).
PHONE = re.compile(
    r"(?:\+\d{1,3}[\s.\-]?)?\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}\b"
    r"|\+\d{1,3}(?:[\s.\-]?\d{2,4}){2,5}\b"
)


def redact_text(text: str) -> str:
    if not text:
        return text

    text = EMAIL.sub("[email]", text)
    text = IPV6.sub("[ip]", text)
    text = IPV4.sub("[ip]", text)
    return PHONE.sub("[phone]", text)


def redact(value, depth: int = 0):
    """A copy of value with PII fields dropped and PII patterns masked."""

    if depth > 30:
        return None

    if isinstance(value, dict):
        return {
            key: redact(item, depth + 1)
            for key, item in value.items()
            if str(key).lower() not in DROPPED_KEYS
        }

    if isinstance(value, (list, tuple)):
        return [redact(item, depth + 1) for item in value]

    if isinstance(value, str):
        return redact_text(value)

    return value
