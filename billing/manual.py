"""
The "none" provider (BILLING_PROVIDER=none, the default).

Self-hosted installs and the test suite: billing is off, every company has
no limits and nothing is ever read-only. Subscriptions, if wanted, are
managed by hand in the database. Every provider call is refused.
"""

from billing.base import BillingDisabledError, BillingProvider

DISABLED = "Billing is not enabled on this installation."


class ManualProvider(BillingProvider):
    name = "none"

    def __init__(self, config=None):
        pass

    def create_checkout(self, **kwargs) -> str:
        raise BillingDisabledError(DISABLED)

    def change_plan(self, **kwargs) -> None:
        raise BillingDisabledError(DISABLED)

    def create_portal(self, **kwargs) -> str:
        raise BillingDisabledError(DISABLED)

    def parse_webhook(self, headers, body, now):
        raise BillingDisabledError(DISABLED)
