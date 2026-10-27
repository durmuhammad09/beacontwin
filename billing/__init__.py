"""
Provider-agnostic billing layer: one BillingProvider interface (billing.base)
with adapters for Paddle (merchant of record, the default paid provider),
Stripe, and "none" (billing off). Domain rules live in core.billing.
"""

from typing import Optional

from billing import config as billing_config
from billing.base import BillingProvider
from billing.config import BillingConfig


def get_provider(config: Optional[BillingConfig] = None) -> BillingProvider:
    config = config or billing_config.load()

    if config.provider == "paddle":
        from billing.paddle import PaddleProvider

        return PaddleProvider(config)

    if config.provider == "stripe":
        from billing.stripe import StripeProvider

        return StripeProvider(config)

    from billing.manual import ManualProvider

    return ManualProvider(config)
