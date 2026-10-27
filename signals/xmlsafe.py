"""
Safe XML parsing for untrusted feeds. Feeds have no business declaring a DTD, so any DOCTYPE / ENTITY is refused
outright (no XXE, no billion laughs); on top of that lxml is told not to resolve entities, load DTDs or touch
the network, and huge trees are off.
"""

import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional

from lxml import etree

from signals.base import ProviderError


_DOCTYPE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)


def parse_xml(body: bytes):
    """The root element. ProviderError for malformed XML or any DTD / entity declaration."""

    if _DOCTYPE.search(body):
        raise ProviderError("The feed declares a DTD or entities, which are not accepted.")

    parser = etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, dtd_validation=False, huge_tree=False,
        remove_comments=True, remove_pis=True,
    )

    try:
        return etree.fromstring(body, parser)
    except (etree.XMLSyntaxError, ValueError):
        raise ProviderError("The feed is not valid XML.") from None


def local(tag) -> str:
    """Tag name without its namespace (comments and processing instructions have no string tag)."""

    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def child_text(element, name: str) -> str:
    for child in element:
        if local(child.tag) == name:
            return (child.text or "").strip()

    return ""


def find_child(element, name: str):
    for child in element:
        if local(child.tag) == name:
            return child

    return None


def parse_date(value: Optional[str]) -> Optional[datetime]:
    """RFC 822 (RSS) or ISO 8601 (Atom, NWS) to naive UTC; None when unreadable."""

    text = (value or "").strip()

    if not text:
        return None

    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None

    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)

    return parsed
