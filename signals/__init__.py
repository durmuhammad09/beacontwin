"""
External risk signals (3.5): providers of outside-world events. See signals/base.py for the provider interface
and core/external_signals.py for storage, matching, alerts and the risk component.
"""

import os
from typing import Dict, List

from signals.base import Event, FeedItem, FetchResult, HttpTransport, Provider, ProviderError, Transport
from signals.gdacs import GdacsProvider
from signals.nws import NwsProvider
from signals.rss import RssProvider


__all__ = [
    "Event", "FeedItem", "FetchResult", "HttpTransport", "Provider", "ProviderError", "Transport",
    "GdacsProvider", "NwsProvider", "RssProvider", "REGISTRY", "enabled", "enabled_providers", "validate_env",
]

# name -> factory. A paid feed (port congestion, geopolitical risk) is one more subclass of Provider registered
# here and listed in SIGNALS_PROVIDERS; its API key is read from its own environment variable.
REGISTRY = {"nws": NwsProvider, "gdacs": GdacsProvider, "rss": RssProvider}
DEFAULT_PROVIDERS = "gdacs,nws,rss"
RETENTION_DAYS = (1, 3650)


def enabled() -> bool:
    return os.getenv("SIGNALS_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")


def provider_names() -> List[str]:
    return [n.strip().lower() for n in os.getenv("SIGNALS_PROVIDERS", DEFAULT_PROVIDERS).split(",") if n.strip()]


def enabled_providers() -> Dict[str, Provider]:
    """name -> provider for the providers switched on in SIGNALS_PROVIDERS (empty when SIGNALS_ENABLED is off)."""

    if not enabled():
        return {}

    return {name: REGISTRY[name]() for name in provider_names() if name in REGISTRY}


def interval_minutes(provider: Provider) -> int:
    """Minutes between fetches of one source: SIGNALS_<NAME>_INTERVAL_MINUTES, never below the provider's minimum."""

    raw = os.getenv(f"SIGNALS_{provider.name.upper()}_INTERVAL_MINUTES")

    try:
        value = int(raw) if raw else provider.min_interval_minutes
    except ValueError:
        value = provider.min_interval_minutes

    return max(value, provider.min_interval_minutes)


def retention_days() -> int:
    return int(os.getenv("SIGNALS_EVENT_RETENTION_DAYS", "30"))


def validate_env() -> None:
    """Refuses to start with a bad signals setting (RuntimeError). Nothing is checked while SIGNALS_ENABLED is off."""

    if not enabled():
        return

    unknown = [n for n in provider_names() if n not in REGISTRY]

    if unknown:
        raise RuntimeError(f"SIGNALS_PROVIDERS names an unknown provider (known: {', '.join(sorted(REGISTRY))}).")

    if "nws" in provider_names() and len(os.getenv("NWS_USER_AGENT", "").strip()) < 8:
        raise RuntimeError(
            "SIGNALS_PROVIDERS includes nws, which requires NWS_USER_AGENT: an application name and contact "
            "(e.g. 'AcmeSupplyTwin/1.0 ops@acme.example'), as the NWS API terms ask."
        )

    for name in provider_names():
        raw = os.getenv(f"SIGNALS_{name.upper()}_INTERVAL_MINUTES")

        if raw and (not raw.isdigit() or not 5 <= int(raw) <= 1440):
            raise RuntimeError(f"SIGNALS_{name.upper()}_INTERVAL_MINUTES must be between 5 and 1440.")

    raw = os.getenv("SIGNALS_EVENT_RETENTION_DAYS", "30")

    if not raw.isdigit() or not RETENTION_DAYS[0] <= int(raw) <= RETENTION_DAYS[1]:
        raise RuntimeError("SIGNALS_EVENT_RETENTION_DAYS must be between 1 and 3650.")
