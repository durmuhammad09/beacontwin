"""
Billing configuration from the environment.

Read on every call (cheap), so a running test can switch providers with
monkeypatch.setenv. main.py validates it once at startup, so a broken
configuration stops the API instead of failing on the first request.

    BILLING_PROVIDER        none (default: billing off, no limits) | paddle | stripe
    BILLING_TRIAL_DAYS      length of the trial new companies get (default 14)
    BILLING_TRIAL_PLAN      plan whose limits apply during the trial (default GROWTH)
    BILLING_RETURN_URL      where the provider sends the customer back (dashboard URL)
    PADDLE_ENVIRONMENT      sandbox | production
    PADDLE_API_KEY, PADDLE_WEBHOOK_SECRET, PADDLE_PRICE_<PLAN>
    STRIPE_API_KEY, STRIPE_WEBHOOK_SECRET, STRIPE_PRICE_<PLAN>
"""

import os
import re
from dataclasses import dataclass, field
from typing import Dict, Optional
from urllib.parse import urlparse


PROVIDERS = ("none", "paddle", "stripe")

PADDLE_ENVIRONMENTS = ("sandbox", "production")

PLACEHOLDERS = {"", "change_me", "changeme", "replace_me", "your_key_here"}

PLAN_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,29}$")


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class BillingConfig:
    provider: str = "none"
    trial_days: int = 14
    trial_plan: str = "GROWTH"
    return_url: str = "http://localhost:8501"
    api_key: str = field(default="", repr=False)
    webhook_secret: str = field(default="", repr=False)
    paddle_environment: str = "sandbox"
    prices: Dict[str, str] = field(default_factory=dict)  # plan code -> provider price id

    @property
    def enabled(self) -> bool:
        return self.provider != "none"

    def price_id(self, plan_code: str) -> Optional[str]:
        return self.prices.get(plan_code)

    def plan_for_price(self, price_id: Optional[str]) -> Optional[str]:
        if not price_id:
            return None

        return next((code for code, price in self.prices.items() if price == price_id), None)


def _prices(prefix: str) -> Dict[str, str]:
    marker = f"{prefix}_PRICE_"
    prices = {}

    for name, value in os.environ.items():
        name = name.upper()

        if name.startswith(marker) and value.strip():
            prices[name[len(marker):]] = value.strip()

    return prices


def load() -> BillingConfig:
    """The current configuration. Raises RuntimeError when it is unusable."""

    provider = _env("BILLING_PROVIDER", "none").lower() or "none"

    if provider not in PROVIDERS:
        raise RuntimeError(f"BILLING_PROVIDER must be one of: {', '.join(PROVIDERS)}.")

    raw_days = _env("BILLING_TRIAL_DAYS", "14")

    try:
        trial_days = int(raw_days)
    except ValueError:
        raise RuntimeError("BILLING_TRIAL_DAYS must be a whole number of days.") from None

    if not 1 <= trial_days <= 90:
        raise RuntimeError("BILLING_TRIAL_DAYS must be between 1 and 90.")

    trial_plan = _env("BILLING_TRIAL_PLAN", "GROWTH").upper()

    if not PLAN_CODE.match(trial_plan):
        raise RuntimeError("BILLING_TRIAL_PLAN must be a plan code such as GROWTH.")

    return_url = _env("BILLING_RETURN_URL", "http://localhost:8501")
    parsed = urlparse(return_url)

    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RuntimeError("BILLING_RETURN_URL must be an http(s) URL (the dashboard address).")

    if provider == "none":
        return BillingConfig(trial_days=trial_days, trial_plan=trial_plan, return_url=return_url)

    prefix = provider.upper()
    api_key = _env(f"{prefix}_API_KEY")
    webhook_secret = _env(f"{prefix}_WEBHOOK_SECRET")

    for name, value in ((f"{prefix}_API_KEY", api_key), (f"{prefix}_WEBHOOK_SECRET", webhook_secret)):
        if value.lower() in PLACEHOLDERS:
            raise RuntimeError(f"{name} must be set when BILLING_PROVIDER={provider}.")

    environment = _env("PADDLE_ENVIRONMENT", "sandbox").lower()

    if provider == "paddle" and environment not in PADDLE_ENVIRONMENTS:
        raise RuntimeError("PADDLE_ENVIRONMENT must be sandbox or production.")

    return BillingConfig(
        provider=provider,
        trial_days=trial_days,
        trial_plan=trial_plan,
        return_url=return_url,
        api_key=api_key,
        webhook_secret=webhook_secret,
        paddle_environment=environment,
        prices=_prices(prefix),
    )
