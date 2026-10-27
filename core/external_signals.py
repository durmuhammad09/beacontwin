"""
External risk signals (3.5): outside-world events (severe weather, natural disasters, news about your suppliers)
matched to suppliers and locations, raised as alerts, shown on the network map and blended into supplier risk.

Data
    external_events   GLOBAL events (company_id NULL) from public feeds, fetched once for all companies and holding
                      no customer data; plus a company's own news items (company_id set), stored only when they
                      matched one of its suppliers.
    signal_matches    per company: event x supplier / location, by distance, country or supplier name. Unique per
                      company, event and node: re-running the match never duplicates a match or an alert.
    signal_fetch_state  ETag / Last-Modified cache, attempt times and the failure back-off of every feed.
    signal_settings   per company: external_risk_weight, radii, news feeds, minimum alert severity.

Flow (worker.py run-once --job signals, every poll in the worker loop; POST /signals/refresh for one company)
    1. fetch_global: each enabled provider at most every SIGNALS_<NAME>_INTERVAL_MINUTES (never below the
       provider's minimum), conditional requests, failures back off (x2 per failure, at most x8). One request for
       all companies.
    2. fetch_company_news: the company's own RSS / Atom feeds (SSRF-checked on every fetch) on the same rules;
       supplier names are matched as whole words, case-insensitively, names under 4 characters are ignored.
    3. match_company: haversine distance <= the event's footprint + the company's radius for the event type
       (inclusive), or the same country for events with no point. Matches for events that no longer reach a node
       are removed.
    4. evaluate_alerts: EXTERNAL_EVENT alerts (rule created on first use, in-app only) for matches of active
       events at or above alert_min_severity; deduped per rule (event + node), resolved automatically when the
       event ends or stops matching.

Time: events are active from starts_at until ends_at (unknown end: while the feed still lists it, at most
STALE_DAYS after it was last seen). All timestamps are naive UTC.

Risk component: 0-100 per supplier from its matches, noisy-or of severity weight x proximity x decay, where the
weight of INFO / WARNING / CRITICAL is 0.25 / 0.6 / 1.0 and a match decays linearly to 0 over DECAY_DAYS after
the event ends. core.risk.blend_external folds it into the supplier risk score with the company's
external_risk_weight (0 switches it off).
"""

import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import signals
from core import alerts as alert_core
from core import risk as risk_rules
from core.errors import ConflictError, NotFoundError
from database.models import (
    AlertRule,
    Alert,
    ExternalEvent,
    Location,
    SignalFetchState,
    SignalMatch,
    SignalSettings,
    Supplier,
)
from database.session import utcnow
from signals import rss as rss_provider
from signals.base import Event, HttpTransport, ProviderError, Transport
from signals.geo import haversine_km


logger = logging.getLogger("supply_chain_worker")

SEVERITY_WEIGHT = {"INFO": 0.25, "WARNING": 0.6, "CRITICAL": 1.0}
SEVERITY_RANK = {"INFO": 0, "WARNING": 1, "CRITICAL": 2}
DECAY_DAYS = 7
STALE_DAYS = 3
MATCH_INTERVAL_MINUTES = 15
MAX_BACKOFF = 8
DEFAULT_RADIUS_KM = 100.0
COUNTRY_PROXIMITY, NAME_PROXIMITY = 0.5, 0.8
MAX_EVENTS_LISTED = 500
MAX_MATCH_EVENTS = 5000
RULE_NAME = "External risk events"
PROVIDER_LABELS = {"nws": "NWS", "gdacs": "GDACS", "rss": "News"}


# ============================================================
# SETTINGS
# ============================================================

def get_settings(db: Session, company_id: int, create: bool = False) -> SignalSettings:
    """The company's settings; defaults (not stored unless create) when it has none yet."""

    row = db.get(SignalSettings, company_id)

    if row is not None:
        return row

    row = SignalSettings(
        company_id=company_id, enabled=True, external_risk_weight=0.2, weather_radius_km=50.0,
        disaster_radius_km=100.0, news_feeds=[], alert_min_severity="WARNING", updated_at=utcnow(),
    )

    if create:
        db.add(row)
        db.flush()

    return row


def clean_feeds(urls) -> List[str]:
    """Validated, de-duplicated news feed URLs (ValueError -> 422)."""

    feeds = []

    for url in urls or []:
        clean = rss_provider.validate_feed_url(url)

        if clean not in feeds:
            feeds.append(clean)

    if len(feeds) > rss_provider.MAX_FEEDS:
        raise ValueError(f"At most {rss_provider.MAX_FEEDS} news feeds.")

    return feeds


def update_settings(db: Session, company_id: int, changes: dict) -> SignalSettings:
    row = get_settings(db, company_id, create=True)

    for field, value in changes.items():
        if value is None:
            continue

        setattr(row, field, clean_feeds(value) if field == "news_feeds" else value)

    return row


def settings_view(row: SignalSettings) -> dict:
    providers = signals.enabled_providers()

    return {
        "enabled": row.enabled,
        "external_risk_weight": row.external_risk_weight,
        "weather_radius_km": row.weather_radius_km,
        "disaster_radius_km": row.disaster_radius_km,
        "news_feeds": list(row.news_feeds or []),
        "alert_min_severity": row.alert_min_severity,
        "server_enabled": signals.enabled(),
        "server_providers": sorted(providers),
        "attribution": [p.attribution for p in providers.values() if p.attribution],
        "min_name_length": rss_provider.MIN_NAME_LENGTH,
        "max_news_feeds": rss_provider.MAX_FEEDS,
    }


def _radius(settings: SignalSettings, event_type: str) -> float:
    if event_type == "WEATHER":
        return settings.weather_radius_km
    if event_type == "DISASTER":
        return settings.disaster_radius_km

    return DEFAULT_RADIUS_KM


# ============================================================
# FETCH STATE (cache, interval, back-off)
# ============================================================

def _state(db: Session, company_id: Optional[int], provider: str, key: str) -> SignalFetchState:
    query = db.query(SignalFetchState).filter(SignalFetchState.provider == provider, SignalFetchState.source_key == key)
    query = query.filter(SignalFetchState.company_id.is_(None) if company_id is None else SignalFetchState.company_id == company_id)
    row = query.first()

    if row is None:
        row = SignalFetchState(company_id=company_id, provider=provider, source_key=key, last_count=0, failures=0)
        db.add(row)
        db.flush()

    return row


def _due(state: SignalFetchState, interval_minutes: int, now: datetime) -> bool:
    if state.last_attempt_at is None:
        return True

    wait = interval_minutes * min(2 ** (state.failures or 0), MAX_BACKOFF)
    return state.last_attempt_at + timedelta(minutes=wait) <= now


def _claim(db: Session, state: SignalFetchState, now: datetime) -> bool:
    """Take the attempt (compare-and-swap on last_attempt_at): two workers never fetch the same feed at once."""

    seen = state.last_attempt_at
    column = SignalFetchState.last_attempt_at
    taken = (
        db.query(SignalFetchState)
        .filter(SignalFetchState.id == state.id, column.is_(None) if seen is None else column == seen)
        .update({column: now}, synchronize_session=False)
    )
    db.commit()
    db.refresh(state)
    return taken == 1


def _finish(db: Session, state: SignalFetchState, ok: bool, status: str, error: Optional[str], count: int, now: datetime, result=None):
    state.last_status = status
    state.last_error = (error or None) and error[:300]
    state.failures = 0 if ok else (state.failures or 0) + 1

    if ok:
        state.last_success_at = now
        state.last_count = count

        if result is not None and not result.not_modified:
            state.etag, state.last_modified = result.etag, result.last_modified

    db.commit()


# ============================================================
# STORING EVENTS
# ============================================================

def _apply(row: ExternalEvent, event: Event, now: datetime) -> None:
    row.type, row.severity, row.severity_label, row.category = event.type, event.severity, event.severity_label, event.category
    row.title, row.latitude, row.longitude, row.radius_km = event.title, event.latitude, event.longitude, event.radius_km
    row.country, row.starts_at, row.ends_at, row.source_url = event.country, event.starts_at, event.ends_at, event.source_url
    row.fetched_at = now


def store_events(db: Session, events: List[Event], company_id: Optional[int], now: datetime) -> Dict[str, ExternalEvent]:
    """Insert or update events by (provider, external id [, company]); {external_id: row}. Does not commit."""

    rows: Dict[str, ExternalEvent] = {}
    by_provider: Dict[str, Dict[str, Event]] = {}

    for event in events:
        by_provider.setdefault(event.provider, {})[event.external_id] = event

    for provider, wanted in by_provider.items():
        ids = list(wanted)

        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            query = db.query(ExternalEvent).filter(ExternalEvent.provider == provider, ExternalEvent.external_id.in_(chunk))
            query = query.filter(ExternalEvent.company_id.is_(None) if company_id is None else ExternalEvent.company_id == company_id)
            rows.update({r.external_id: r for r in query})

        for external_id, event in wanted.items():
            row = rows.get(external_id)

            if row is None:
                row = ExternalEvent(company_id=company_id, provider=provider, external_id=external_id, created_at=now)
                db.add(row)
                rows[external_id] = row

            _apply(row, event, now)

    db.flush()
    return rows


def _end_unlisted(db: Session, provider: str, listed: set, now: datetime) -> int:
    """An authoritative 'active alerts' list (NWS): events it no longer lists have been cancelled or expired."""

    query = db.query(ExternalEvent).filter(
        ExternalEvent.company_id.is_(None), ExternalEvent.provider == provider,
        or_(ExternalEvent.ends_at.is_(None), ExternalEvent.ends_at > now),
    )
    ended = 0

    for row in query:
        if row.external_id not in listed:
            row.ends_at = now
            ended += 1

    return ended


# ============================================================
# FETCHING
# ============================================================

def fetch_global(db: Session, transport: Optional[Transport] = None, now: Optional[datetime] = None, force: bool = False) -> dict:
    """Fetch every enabled public provider that is due. {provider: status}; never raises for a feed failure."""

    now = now or utcnow()
    transport = transport or HttpTransport()
    out: Dict[str, str] = {}

    for name, provider in signals.enabled_providers().items():
        if name == "rss":
            continue

        for url in provider.urls():
            key = rss_provider.feed_key(url)
            state = _state(db, None, name, key)
            db.commit()

            if not force and not _due(state, signals.interval_minutes(provider), now):
                out[name] = "CACHED"
                continue

            if not _claim(db, state, now):
                out[name] = "BUSY"
                continue

            try:
                result = provider.fetch(transport, url, state.etag, state.last_modified)

                if result.not_modified:
                    _finish(db, state, True, "NOT_MODIFIED", None, state.last_count, now, result)
                    out[name] = "NOT_MODIFIED"
                    continue

                store_events(db, result.events, None, now)

                if getattr(provider, "lists_active_only", False):
                    _end_unlisted(db, name, {e.external_id for e in result.events}, now)

                _finish(db, state, True, "OK", None, len(result.events), now, result)
                out[name] = "OK"
            except ProviderError as exc:
                db.rollback()
                state = _state(db, None, name, key)
                _finish(db, state, False, "ERROR", str(exc), 0, now)
                out[name] = "ERROR"
            except IntegrityError:
                db.rollback()  # another worker stored the same event first; the next run sees it
                out[name] = "ERROR"

    return out


def _supplier_patterns(db: Session, company_id: int) -> Dict[int, "object"]:
    patterns = {}

    for supplier_id, name in db.query(Supplier.id, Supplier.name).filter(Supplier.company_id == company_id):
        pattern = rss_provider.name_pattern(name)

        if pattern is not None:
            patterns[supplier_id] = pattern

    return patterns


def fetch_company_news(
    db: Session, company_id: int, transport: Optional[Transport] = None, now: Optional[datetime] = None, force: bool = False,
) -> dict:
    """Fetch the company's own news feeds that are due and store the items that name one of its suppliers."""

    now = now or utcnow()
    transport = transport or HttpTransport()
    settings = get_settings(db, company_id)
    out = {"feeds": 0, "fetched": 0, "errors": 0, "matched_items": 0}
    provider = signals.enabled_providers().get("rss")

    if provider is None or not settings.news_feeds:
        return out

    patterns = _supplier_patterns(db, company_id)

    for url in settings.news_feeds:
        out["feeds"] += 1

        try:
            url = rss_provider.validate_feed_url(url)
        except ValueError:
            out["errors"] += 1
            continue

        key = rss_provider.feed_key(url)
        state = _state(db, company_id, "rss", key)
        db.commit()

        if not force and not _due(state, signals.interval_minutes(provider), now):
            continue

        if not _claim(db, state, now):
            continue

        try:
            result = provider.fetch(transport, url, state.etag, state.last_modified)

            if result.not_modified:
                _finish(db, state, True, "NOT_MODIFIED", None, state.last_count, now, result)
                continue

            out["matched_items"] += _store_news(db, company_id, url, result.items, patterns, now)
            _finish(db, state, True, "OK", None, len(result.items), now, result)
            out["fetched"] += 1
        except ProviderError as exc:
            db.rollback()
            _finish(db, _state(db, company_id, "rss", key), False, "ERROR", str(exc), 0, now)
            out["errors"] += 1
        except IntegrityError:
            db.rollback()
            out["errors"] += 1

    return out


def _store_news(db: Session, company_id: int, url: str, items, patterns: dict, now: datetime) -> int:
    events: List[Event] = []
    names: Dict[str, List[int]] = {}
    cutoff = now - timedelta(days=rss_provider.NEWS_TTL_DAYS)

    for item in items:
        published = item.published or now

        if published < cutoff or published > now + timedelta(days=1):
            continue

        found = rss_provider.match_names(f"{item.title} {item.summary}", patterns)

        if not found:
            continue

        (external_id,) = rss_provider.item_id(item, url)
        names[external_id] = found
        events.append(Event(
            provider="rss", external_id=external_id, type="NEWS", severity=rss_provider.news_severity(item),
            title=item.title, category="news", severity_label="News", starts_at=published,
            ends_at=published + timedelta(days=rss_provider.NEWS_TTL_DAYS), source_url=item.link,
        ))

    rows = store_events(db, events, company_id, now)

    for external_id, supplier_ids in names.items():
        for supplier_id in supplier_ids:
            _upsert_match(db, company_id, rows[external_id], supplier_id, None, "NAME", None, now)

    db.flush()
    return len(events)


# ============================================================
# MATCHING
# ============================================================

def _upsert_match(db, company_id, event, supplier_id, location_id, kind, distance, now, existing=None) -> SignalMatch:
    if existing is None:
        query = db.query(SignalMatch).filter(SignalMatch.company_id == company_id, SignalMatch.event_id == event.id)
        query = query.filter(SignalMatch.supplier_id == supplier_id if supplier_id else SignalMatch.location_id == location_id)
        existing = query.first()

    if existing is None:
        existing = SignalMatch(
            company_id=company_id, event_id=event.id, supplier_id=supplier_id, location_id=location_id,
            created_at=now,
        )
        db.add(existing)

    existing.match_kind, existing.distance_km, existing.last_seen_at = kind, distance, now
    return existing


def _window_filter(now: datetime):
    """Events that are active now or ended within DECAY_DAYS (the ones that can still weigh on the risk score)."""

    return or_(
        ExternalEvent.ends_at >= now - timedelta(days=DECAY_DAYS),
        and_(ExternalEvent.ends_at.is_(None), ExternalEvent.fetched_at >= now - timedelta(days=DECAY_DAYS + STALE_DAYS)),
    )


def event_end(event: ExternalEvent) -> datetime:
    """When the event ended or will end; an unknown end is STALE_DAYS after the feed last listed it."""

    return event.ends_at or (event.fetched_at + timedelta(days=STALE_DAYS))


def is_active(event: ExternalEvent, now: datetime) -> bool:
    return (event.starts_at is None or event.starts_at <= now) and event_end(event) > now


def match_event(event, node: dict, settings) -> Optional[tuple]:
    """(match_kind, distance_km) when the event touches the node, else None. node: latitude, longitude, country."""

    if event.latitude is not None and event.longitude is not None:
        if node["latitude"] is None or node["longitude"] is None:
            return None

        reach = (event.radius_km or 0.0) + _radius(settings, event.type)

        if abs(node["latitude"] - event.latitude) > reach / 111.0 + 0.01:  # cheap box test before the trigonometry
            return None

        distance = haversine_km(event.latitude, event.longitude, node["latitude"], node["longitude"])
        return ("RADIUS", round(distance, 1)) if distance <= reach else None

    if event.country and node["country"] and event.country.upper() == node["country"].upper():
        return "COUNTRY", None

    return None


def _nodes(db: Session, company_id: int):
    suppliers = [
        {"kind": "supplier", "id": i, "latitude": lat, "longitude": lon, "country": country}
        for i, lat, lon, country in db.query(Supplier.id, Supplier.latitude, Supplier.longitude, Supplier.country).filter(
            Supplier.company_id == company_id)
    ]
    locations = [
        {"kind": "location", "id": i, "latitude": lat, "longitude": lon, "country": country}
        for i, lat, lon, country in db.query(Location.id, Location.latitude, Location.longitude, Location.country).filter(
            Location.company_id == company_id, Location.is_active.is_(True))
    ]
    return suppliers + locations


def match_company(db: Session, company_id: int, now: Optional[datetime] = None) -> dict:
    """Recompute the geographic matches of the company's nodes with the global events. Idempotent. Commits."""

    now = now or utcnow()
    settings = get_settings(db, company_id)
    events = (
        db.query(ExternalEvent)
        .filter(ExternalEvent.company_id.is_(None), ExternalEvent.type != "NEWS", _window_filter(now))
        .order_by(ExternalEvent.id)
        .limit(MAX_MATCH_EVENTS)
        .all()
    )
    nodes = _nodes(db, company_id)
    wanted = {}

    for event in events:
        for node in nodes:
            hit = match_event(event, node, settings)

            if hit is not None:
                wanted[(event.id, node["kind"], node["id"])] = hit

    ids = [e.id for e in events]
    existing = {}

    for start in range(0, len(ids), 500):
        for m in db.query(SignalMatch).filter(
            SignalMatch.company_id == company_id, SignalMatch.event_id.in_(ids[start:start + 500])
        ):
            existing[(m.event_id, "supplier" if m.supplier_id else "location", m.supplier_id or m.location_id)] = m

    by_id = {e.id: e for e in events}
    created = removed = 0

    for key, (kind, distance) in wanted.items():
        current = existing.get(key)
        created += current is None
        _upsert_match(
            db, company_id, by_id[key[0]], key[2] if key[1] == "supplier" else None,
            key[2] if key[1] == "location" else None, kind, distance, now, existing=current,
        )

    for key, match in existing.items():
        if key not in wanted:
            db.delete(match)
            removed += 1

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"events": len(events), "matches": 0, "created": 0, "removed": 0, "error": "conflict"}

    return {"events": len(events), "matches": len(wanted), "created": created, "removed": removed}


# ============================================================
# ALERTS
# ============================================================

def _describe(event: ExternalEvent, kind: str, distance: Optional[float]) -> str:
    who = PROVIDER_LABELS.get(event.provider, event.provider.upper())

    if event.type == "NEWS":
        text = f"news: {event.title[:90]}"
    else:
        label = " ".join(p for p in (who, (event.severity_label or "").lower(), event.category or event.type.lower(), "alert") if p)
        text = label

    if kind == "RADIUS" and distance is not None:
        text += f" within {distance:.0f} km"
    elif kind == "COUNTRY":
        text += " in the same country"

    if event.starts_at is not None:
        text += f", since {event.starts_at.date().isoformat()}"

    return text


def findings(db: Session, company_id: int, now: Optional[datetime] = None) -> List[alert_core.Finding]:
    """One alert finding per match of an active event at or above the company's minimum severity."""

    now = now or utcnow()
    floor = SEVERITY_RANK[get_settings(db, company_id).alert_min_severity]
    names = {
        "supplier": dict(db.query(Supplier.id, Supplier.name).filter(Supplier.company_id == company_id)),
        "location": dict(db.query(Location.id, Location.code).filter(Location.company_id == company_id)),
    }
    out = []

    for match, event in _visible_matches(db, company_id, now):
        if SEVERITY_RANK[event.severity] < floor or not is_active(event, now):
            continue

        node_kind = "supplier" if match.supplier_id else "location"
        node_id = match.supplier_id or match.location_id
        label = "Supplier" if node_kind == "supplier" else "Location"
        out.append(alert_core.Finding(
            key=f"E{event.id}@{'S' if node_kind == 'supplier' else 'L'}{node_id}",
            severity=event.severity,
            message=f"{label} {names[node_kind].get(node_id, '?')}: {_describe(event, match.match_kind, match.distance_km)}.",
            supplier_id=match.supplier_id, location_id=match.location_id,
            details={
                "event_id": event.id, "provider": event.provider, "type": event.type, "title": event.title,
                "match_kind": match.match_kind, "distance_km": match.distance_km, "source_url": event.source_url,
                "starts_at": event.starts_at.isoformat() if event.starts_at else None,
                "ends_at": event.ends_at.isoformat() if event.ends_at else None,
            },
            rank=-SEVERITY_WEIGHT[event.severity] * 100 + (match.distance_km or 0.0) / 1000.0,
        ))

    return out


def ensure_rule(db: Session, company_id: int) -> AlertRule:
    """The company's EXTERNAL_EVENT rule (in-app only), created on first use. A rule an admin switched off stays off."""

    rule = db.query(AlertRule).filter(AlertRule.company_id == company_id, AlertRule.type == "EXTERNAL_EVENT").order_by(AlertRule.id).first()

    if rule is None:
        rule = AlertRule(company_id=company_id, name=RULE_NAME, type="EXTERNAL_EVENT", channel="NONE", is_active=True)
        db.add(rule)
        db.flush()

    return rule


def evaluate_alerts(db: Session, company_id: int, now: Optional[datetime] = None) -> dict:
    """Create / refresh / auto-resolve EXTERNAL_EVENT alerts for the company's rules, link them to the matches. Commits."""

    now = now or utcnow()
    ensure_rule(db, company_id)
    found = findings(db, company_id, now)
    totals = {"created": 0, "refreshed": 0, "resolved": 0, "not_raised": 0}

    for rule in db.query(AlertRule).filter(
        AlertRule.company_id == company_id, AlertRule.type == "EXTERNAL_EVENT", AlertRule.is_active.is_(True)
    ).order_by(AlertRule.id).all():
        counts = alert_core.apply_findings(db, rule, found, now)

        for k, v in counts.items():
            totals[k] += v

    db.commit()
    link_alerts(db, company_id)
    db.commit()
    return totals


def link_alerts(db: Session, company_id: int) -> None:
    """signal_matches.alert_id = the oldest live EXTERNAL_EVENT alert of the same event and node."""

    live = (
        db.query(Alert).filter(Alert.company_id == company_id, Alert.type == "EXTERNAL_EVENT", Alert.status.in_(alert_core.LIVE))
        .order_by(Alert.id).all()
    )
    by_key: Dict[str, int] = {}

    for a in live:
        by_key.setdefault(a.dedupe_key, a.id)

    for match in db.query(SignalMatch).filter(SignalMatch.company_id == company_id):
        key = f"E{match.event_id}@{'S' + str(match.supplier_id) if match.supplier_id else 'L' + str(match.location_id)}"
        alert_id = by_key.get(key)

        if match.alert_id != alert_id and (alert_id is not None or match.alert_id is not None):
            match.alert_id = alert_id or match.alert_id


# ============================================================
# READING: events, overlay, risk exposure
# ============================================================

def _visible_matches(db: Session, company_id: int, now: datetime):
    """(match, event) of this company for events in the risk window (global events only through their matches)."""

    return (
        db.query(SignalMatch, ExternalEvent)
        .join(ExternalEvent, ExternalEvent.id == SignalMatch.event_id)
        .filter(
            SignalMatch.company_id == company_id,
            or_(ExternalEvent.company_id.is_(None), ExternalEvent.company_id == company_id),
            _window_filter(now),
        )
        .order_by(SignalMatch.id)
        .all()
    )


def _contribution(event: ExternalEvent, match: SignalMatch, settings, now: datetime) -> float:
    """0-100: severity weight x proximity x decay after the event ended."""

    if match.match_kind == "RADIUS" and match.distance_km is not None:
        reach = (event.radius_km or 0.0) + _radius(settings, event.type)
        proximity = 1.0 if reach <= 0 else max(0.5, 1.0 - 0.5 * match.distance_km / reach)
    elif match.match_kind == "NAME":
        proximity = NAME_PROXIMITY
    else:
        proximity = COUNTRY_PROXIMITY

    end = event_end(event)
    decay = 1.0 if end > now else max(0.0, 1.0 - (now - end).total_seconds() / (DECAY_DAYS * 86400.0))
    return round(SEVERITY_WEIGHT[event.severity] * proximity * decay * 100.0, 1)


def exposure(db: Session, company_id: int, now: Optional[datetime] = None) -> dict:
    """
    {"supplier": {id: {...}}, "location": {id: {...}}, "settings": row}; per node: score (0-100, noisy-or of its
    matches) and events, strongest first: event_id, text, severity, provider, active, contribution, source_url.
    One query for all nodes.
    """

    now = now or utcnow()
    settings = get_settings(db, company_id)
    out = {"supplier": {}, "location": {}, "settings": settings}

    for match, event in _visible_matches(db, company_id, now):
        kind = "supplier" if match.supplier_id else "location"
        node = out[kind].setdefault(match.supplier_id or match.location_id, {"events": [], "score": 0.0})
        node["events"].append({
            "event_id": event.id, "provider": event.provider, "type": event.type, "severity": event.severity,
            "title": event.title, "text": _describe(event, match.match_kind, match.distance_km),
            "match_kind": match.match_kind, "distance_km": match.distance_km, "active": is_active(event, now),
            "contribution": _contribution(event, match, settings, now), "source_url": event.source_url,
            "starts_at": event.starts_at, "ends_at": event.ends_at,
        })

    for kind in ("supplier", "location"):
        for node in out[kind].values():
            node["events"].sort(key=lambda e: -e["contribution"])
            remaining = 1.0

            for e in node["events"]:
                remaining *= 1.0 - e["contribution"] / 100.0

            node["score"] = round(100.0 * (1.0 - remaining), 1)

    return out


def explain(base_score: float, blended: float, events: List[dict], weight: float) -> Optional[str]:
    """'Score rose from 34 to 52 because of GDACS red flood alert within 40 km, since 2026-10-18.'"""

    if not events or weight <= 0 or round(blended) == round(base_score):
        return None

    top = events[0]
    extra = f" (and {len(events) - 1} more event{'s' if len(events) > 2 else ''})" if len(events) > 1 else ""
    state = "" if top["active"] else " (ended, fading out)"
    return f"Score rose from {round(base_score)} to {round(blended)} because of {top['text']}{state}{extra}."


def supplier_adjustments(db: Session, company_id: int, now: Optional[datetime] = None) -> dict:
    """{supplier_id: {external_score, events}} plus the company's weight, for the supplier risk report and the map."""

    data = exposure(db, company_id, now)
    return {"weight": data["settings"].external_risk_weight, "suppliers": data["supplier"], "locations": data["location"]}


def apply_to_assessment(assessment: dict, adjustments: dict, supplier_id: int) -> dict:
    """The supplier risk assessment blended with the external component, with the breakdown for the UI."""

    node = adjustments["suppliers"].get(supplier_id, {"score": 0.0, "events": []})
    weight = adjustments["weight"]
    blended = risk_rules.blend_external(assessment, node["score"], weight)
    blended["external_events"] = node["events"][:5]
    blended["external_events_total"] = len(node["events"])
    blended["explanation"] = explain(blended["internal_score"], blended["score"], node["events"], weight)
    return blended


# ============================================================
# API HELPERS
# ============================================================

def _event_row(event: ExternalEvent, matches: List[SignalMatch], names: dict, now: datetime) -> dict:
    return {
        "id": event.id, "provider": event.provider, "scope": "COMPANY" if event.company_id else "GLOBAL",
        "type": event.type, "severity": event.severity, "severity_label": event.severity_label,
        "category": event.category, "title": event.title, "latitude": event.latitude, "longitude": event.longitude,
        "radius_km": event.radius_km, "country": event.country, "starts_at": event.starts_at, "ends_at": event.ends_at,
        "source_url": event.source_url, "fetched_at": event.fetched_at, "active": is_active(event, now),
        "matches": [
            {
                "match_kind": m.match_kind, "distance_km": m.distance_km, "alert_id": m.alert_id,
                "supplier_id": m.supplier_id, "location_id": m.location_id,
                "node_name": names["supplier"].get(m.supplier_id) if m.supplier_id else names["location"].get(m.location_id),
            }
            for m in matches
        ],
    }


def _names(db: Session, company_id: int) -> dict:
    return {
        "supplier": dict(db.query(Supplier.id, Supplier.name).filter(Supplier.company_id == company_id)),
        "location": dict(db.query(Location.id, Location.code).filter(Location.company_id == company_id)),
    }


def _visible_event_query(db: Session, company_id: int):
    matched = db.query(SignalMatch.event_id).filter(SignalMatch.company_id == company_id)
    return db.query(ExternalEvent).filter(
        or_(ExternalEvent.company_id == company_id, and_(ExternalEvent.company_id.is_(None), ExternalEvent.id.in_(matched)))
    )


def list_events(
    db: Session, company_id: int, active_only: bool = True, event_type: Optional[str] = None,
    severity: Optional[str] = None, limit: int = 100, offset: int = 0, now: Optional[datetime] = None,
) -> List[dict]:
    """Events matched to this company, plus its own news items (never another company's)."""

    now = now or utcnow()
    query = _visible_event_query(db, company_id)

    if event_type:
        query = query.filter(ExternalEvent.type == event_type)

    if severity:
        query = query.filter(ExternalEvent.severity == severity)

    if active_only:
        query = query.filter(
            or_(
                ExternalEvent.ends_at > now,
                and_(ExternalEvent.ends_at.is_(None), ExternalEvent.fetched_at >= now - timedelta(days=STALE_DAYS)),
            ),
            or_(ExternalEvent.starts_at.is_(None), ExternalEvent.starts_at <= now),
        )

    events = query.order_by(ExternalEvent.starts_at.desc(), ExternalEvent.id.desc()).offset(offset).limit(min(limit, MAX_EVENTS_LISTED)).all()
    return _rows(db, company_id, events, now)


def _rows(db: Session, company_id: int, events: List[ExternalEvent], now: datetime) -> List[dict]:
    ids = [e.id for e in events]
    grouped: Dict[int, List[SignalMatch]] = {}

    if ids:
        for m in db.query(SignalMatch).filter(SignalMatch.company_id == company_id, SignalMatch.event_id.in_(ids)).order_by(SignalMatch.id):
            grouped.setdefault(m.event_id, []).append(m)

    names = _names(db, company_id)
    return [_event_row(e, grouped.get(e.id, []), names, now) for e in events]


def get_event(db: Session, company_id: int, event_id: int, now: Optional[datetime] = None) -> dict:
    event = _visible_event_query(db, company_id).filter(ExternalEvent.id == event_id).first()

    if event is None:
        raise NotFoundError("Event not found.")

    return _rows(db, company_id, [event], now or utcnow())[0]


def overlay(db: Session, company_id: int, now: Optional[datetime] = None) -> List[dict]:
    """Active matched events with a position, for the network map: point, radius and the nodes they touch."""

    now = now or utcnow()
    grouped: Dict[int, dict] = {}
    settings = get_settings(db, company_id)

    for match, event in _visible_matches(db, company_id, now):
        if not is_active(event, now):
            continue

        row = grouped.setdefault(event.id, {
            "id": event.id, "provider": event.provider, "type": event.type, "severity": event.severity,
            "title": event.title, "latitude": event.latitude, "longitude": event.longitude,
            "radius_km": event.radius_km, "country": event.country,
            "effective_radius_km": round((event.radius_km or 0.0) + _radius(settings, event.type), 1),
            "starts_at": event.starts_at, "ends_at": event.ends_at, "source_url": event.source_url, "node_ids": [],
        })
        row["node_ids"].append(f"supplier:{match.supplier_id}" if match.supplier_id else f"location:{match.location_id}")

    return list(grouped.values())


# ============================================================
# REFRESH / WORKER
# ============================================================

def purge(db: Session, now: Optional[datetime] = None) -> int:
    """Delete events (and with them their matches) that ended more than SIGNALS_EVENT_RETENTION_DAYS ago."""

    now = now or utcnow()
    cutoff = now - timedelta(days=signals.retention_days())
    ids = [
        i for (i,) in db.query(ExternalEvent.id).filter(
            or_(ExternalEvent.ends_at < cutoff, and_(ExternalEvent.ends_at.is_(None), ExternalEvent.fetched_at < cutoff))
        ).limit(5000)
    ]

    if ids:
        db.query(SignalMatch).filter(SignalMatch.event_id.in_(ids)).delete(synchronize_session=False)
        db.query(ExternalEvent).filter(ExternalEvent.id.in_(ids)).delete(synchronize_session=False)
        db.commit()

    return len(ids)


def refresh_company(
    db: Session, company_id: int, transport: Optional[Transport] = None, now: Optional[datetime] = None, force: bool = False,
    fetch_public: bool = True,
) -> dict:
    """Fetch what is due (public feeds are shared, so they respect their intervals), match and alert for one company."""

    if not signals.enabled():
        raise ConflictError("External signals are not enabled on this server (SIGNALS_ENABLED=false).")

    now = now or utcnow()
    settings = get_settings(db, company_id, create=True)
    db.commit()

    if not settings.enabled:
        return {"status": "DISABLED"}

    result = {"status": "OK"}

    if fetch_public:
        result["public"] = fetch_global(db, transport, now, force)

    result["news"] = fetch_company_news(db, company_id, transport, now, force)
    result["matches"] = match_company(db, company_id, now)
    result["alerts"] = evaluate_alerts(db, company_id, now)
    return result


def run_due(session_factory, now: Optional[datetime] = None, transport: Optional[Transport] = None, force: bool = False) -> dict:
    """
    The worker step: fetch the public feeds that are due once, then update every active company of this region
    (news feeds, matches, alerts, notifications) when something changed or its last match is older than
    MATCH_INTERVAL_MINUTES. Never raises for one company's failure.
    """

    from core import jobs  # late: jobs imports alerts, which this module imports

    now = now or utcnow()
    counts = {"public": {}, "companies": 0, "updated": 0, "failed": 0, "purged": 0}

    if not signals.enabled():
        return counts

    with session_factory() as db:
        counts["public"] = fetch_global(db, transport, now, force)
        counts["purged"] = purge(db, now)
        company_ids = jobs.active_company_ids(db)

    changed = "OK" in counts["public"].values()

    for company_id in company_ids:
        counts["companies"] += 1

        try:
            with session_factory() as db:
                settings = get_settings(db, company_id)

                if not settings.enabled:
                    continue

                state = _state(db, company_id, "match", "all")
                db.commit()

                if not (force or changed or settings.news_feeds or _due(state, MATCH_INTERVAL_MINUTES, now)):
                    continue

                state.last_attempt_at, state.last_status = now, "OK"
                db.commit()
                refresh_company(db, company_id, transport, now, force, fetch_public=False)
                alert_core.notify_company(db, company_id, now.date(), now)
                counts["updated"] += 1
        except Exception as exc:  # one company must not stop the others (class name only: messages could carry data)
            logger.error("Signals step failed for company %s: %s", company_id, type(exc).__name__)
            counts["failed"] += 1

    return counts
