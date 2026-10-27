"""
News: a generic RSS 2.0 / Atom provider over a company-configured list of feed URLs, plus whole-word matching of
supplier names in the items.

Feed URLs are tenant input, so they are an SSRF risk: validate_feed_url() accepts only plain https URLs with a
host name (no credentials, no IP literals, no single-label or local hosts, no odd ports) and the fetch goes through
integrations/http.py, which resolves the host and refuses non-public addresses, follows redirects only within the
same host and caps the size. The feed's own terms apply to whoever configures it; the operator is not the licensee.

Matching: a supplier name matches an item when it appears as a whole word / phrase (case-insensitive, not inside a
longer word) in the title or summary, and only names of at least MIN_NAME_LENGTH characters are considered, so a
supplier called "Max" or "Li" cannot match half the internet.
"""

import hashlib
import ipaddress
import re
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from signals.base import FeedItem, FetchResult, Provider, ProviderError, clean_text
from signals.xmlsafe import child_text, find_child, local, parse_date, parse_xml


MIN_NAME_LENGTH = 4
MAX_FEEDS = 10
MAX_ITEMS = 300
MAX_URL_LENGTH = 500
NEWS_TTL_DAYS = 7  # a news item is "active" this long after publication
WARNING_WORDS = re.compile(
    r"(?<!\w)(strike|fire|explosion|bankrupt\w*|insolven\w*|recall|sanctions?|lockout|shutdown|closure|flood\w*|"
    r"earthquake|fraud|cyber ?attack|ransomware|collapse|fatal\w*|evacuat\w*)(?!\w)",
    re.IGNORECASE,
)


def validate_feed_url(url) -> str:
    """The normalised URL, or ValueError (422) with a message that does not echo the URL."""

    text = str(url or "").strip()

    if not text or len(text) > MAX_URL_LENGTH:
        raise ValueError(f"A feed URL must be 1-{MAX_URL_LENGTH} characters.")

    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise ValueError("A feed URL is not valid.") from None

    host = (parts.hostname or "").lower().rstrip(".")

    if parts.scheme != "https" or not host:
        raise ValueError("Feed URLs must be plain https:// URLs.")

    if parts.username is not None or parts.password is not None:
        raise ValueError("Feed URLs must not contain credentials.")

    if port not in (None, 443):
        raise ValueError("Feed URLs must use the default https port.")

    try:
        ipaddress.ip_address(host)
        is_ip = True
    except ValueError:
        is_ip = False

    if is_ip:
        raise ValueError("Feed URLs must use a host name, not an IP address.")

    if "." not in host or host.endswith((".local", ".internal", ".localhost", ".lan", ".home")):
        raise ValueError("Feed URLs must point to a public host name.")

    return text


def feed_key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


class RssProvider(Provider):
    name = "rss"
    label = "News"
    event_type = "NEWS"
    min_interval_minutes = 60
    max_bytes = 3 * 1024 * 1024
    attribution = "News: the feeds your administrators configured"

    def urls(self) -> List[str]:
        return []  # tenant feeds come from the company's settings

    def hosts_for(self, url: str) -> Sequence[str]:
        return ((urlsplit(url).hostname or "").lower(),)

    def parse(self, body: bytes) -> FetchResult:
        root = parse_xml(body)
        name = local(root.tag)
        result = FetchResult()

        if name == "rss":
            channel = find_child(root, "channel")
            entries = [c for c in (channel if channel is not None else []) if local(c.tag) == "item"]
        elif name == "feed":
            entries = [c for c in root if local(c.tag) == "entry"]
        elif name == "RDF":
            entries = [c for c in root if local(c.tag) == "item"]
        else:
            raise ProviderError("The feed is neither RSS nor Atom.")

        for entry in entries[:MAX_ITEMS]:
            title = clean_text(child_text(entry, "title"), 300)
            summary = clean_text(child_text(entry, "description") or child_text(entry, "summary") or child_text(entry, "content"), 2000)
            link = child_text(entry, "link")

            if not link:  # Atom: <link href="..."/>
                for child in entry:
                    if local(child.tag) == "link" and child.get("href"):
                        link = child.get("href")
                        break

            guid = child_text(entry, "guid") or child_text(entry, "id") or link or title

            if not title or not guid:
                result.skipped += 1
                continue

            published = parse_date(child_text(entry, "pubDate") or child_text(entry, "published") or child_text(entry, "updated") or child_text(entry, "date"))
            result.items.append(FeedItem(guid=guid, title=title, summary=summary, link=link or None, published=published))

        return result


def name_pattern(name: str) -> Optional["re.Pattern"]:
    """Whole-word, case-insensitive pattern for a supplier name; None when the name is too short to be safe."""

    text = " ".join(str(name or "").split())

    if len(text) < MIN_NAME_LENGTH:
        return None

    return re.compile(r"(?<!\w)" + r"\s+".join(re.escape(w) for w in text.split(" ")) + r"(?!\w)", re.IGNORECASE)


def match_names(text: str, names: Dict[int, "re.Pattern"]) -> List[int]:
    """Ids of the names found in the text as whole words."""

    return [key for key, pattern in names.items() if pattern.search(text)]


def news_severity(item: FeedItem) -> str:
    return "WARNING" if WARNING_WORDS.search(f"{item.title} {item.summary}") else "INFO"


def item_id(item: FeedItem, url: str) -> Tuple[str, ...]:
    """Stable id of an item within its feed."""

    return (hashlib.sha256(f"{url}\n{item.guid}".encode("utf-8")).hexdigest()[:40],)
