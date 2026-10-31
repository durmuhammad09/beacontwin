"""
Subscription billing: plans, trials, plan limits, read-only mode after a
subscription ends, monthly usage metering, and applying provider webhooks.

BILLING_PROVIDER=none (the default) switches all of it off: no limits, no
read-only mode, no metering. Existing installs behave exactly as before.

Rules
- Every limit failure and the read-only mode raise PaymentRequiredError
  (HTTP 402) with a message telling the owner how to upgrade.
- Read-only means writes are refused. Data is NEVER deleted or hidden
  because of billing; reads keep working.
- A company without a subscription row (created before billing existed,
  or by a script) is treated as the internal UNLIMITED plan: billing must
  never lock out an existing customer by accident.
- Webhooks are applied only to a subscription we can prove belongs to the
  company: by the provider subscription id we stored, or, for the first
  event of a new subscription, by the company id AND the random
  checkout_ref we put on the checkout ourselves.
- 3.12: a plan paid outside the provider (bank transfer against an
  invoice) is set by the operator (scripts/set_plan.py) and runs until a
  date; after it the workspace is read-only, like an expired trial.
"""

import hmac
import json
import logging
import secrets
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from billing import config as billing_config
from billing import get_provider
from billing.base import ProviderEvent
from core.errors import ConflictError, NotFoundError, PaymentRequiredError
from database.models import AuditLog, BillingEvent, Company, Location, Plan, Product, Subscription, UsageCounter, User
from database.session import utcnow


logger = logging.getLogger("supply_chain_api")


LIMIT_KEYS = ("max_products", "max_locations", "max_users", "ai_queries_per_month", "integrations_allowed")

UNLIMITED = "UNLIMITED"

# Seeded by migration 0010 and, for fresh databases (tests), by
# ensure_default_plans. Existing rows are never overwritten: the operator
# may tune limits in the database. None = unlimited.
DEFAULT_PLANS = (
    {
        "code": "STARTER", "name": "Starter", "is_public": True, "sort_order": 10,
        "limits": {"max_products": 500, "max_locations": 3, "max_users": 3,
                   "ai_queries_per_month": 300, "integrations_allowed": False},
    },
    {
        "code": "GROWTH", "name": "Growth", "is_public": True, "sort_order": 20,
        "limits": {"max_products": 5000, "max_locations": 15, "max_users": 15,
                   "ai_queries_per_month": 3000, "integrations_allowed": True},
    },
    {
        "code": "ENTERPRISE", "name": "Enterprise", "is_public": True, "sort_order": 30,
        "limits": {"max_products": None, "max_locations": None, "max_users": None,
                   "ai_queries_per_month": None, "integrations_allowed": True},
    },
    {
        "code": UNLIMITED, "name": "Unlimited (internal)", "is_public": False, "sort_order": 90,
        "limits": {"max_products": None, "max_locations": None, "max_users": None,
                   "ai_queries_per_month": None, "integrations_allowed": True},
    },
)

METRIC_AI_QUERIES = "ai_queries"
METRIC_API_CALLS = "api_calls"

# A provider subscription in one of these states is still running: changing
# plan goes through the provider (no second subscription).
LIVE_STATUSES = ("active", "trialing", "past_due", "paused")

READ_ONLY_MESSAGE = (
    "Your subscription has ended, so this workspace is read-only. Your data is safe and still visible. "
    "The account owner can choose a plan under Billing to make changes again."
)

LIMIT_LABELS = {"max_products": "products", "max_locations": "locations", "max_users": "active users"}


# ============================================================
# CONFIG
# ============================================================

def enabled() -> bool:
    return billing_config.load().enabled


def current_period(now: Optional[datetime] = None) -> str:
    return (now or utcnow()).strftime("%Y-%m")


# ============================================================
# PLANS
# ============================================================

def _insert(db: Session):
    """INSERT with ON CONFLICT support for the database in use."""

    name = db.get_bind().dialect.name

    if name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:  # pragma: no cover - only PostgreSQL and SQLite are supported
        raise RuntimeError(f"Unsupported database for billing: {name}")

    return insert


def ensure_default_plans(db: Session) -> None:
    """Insert any missing default plan (never changes an existing one)."""

    existing = {code for (code,) in db.query(Plan.code)}
    missing = [p for p in DEFAULT_PLANS if p["code"] not in existing]

    if not missing:
        return

    insert = _insert(db)
    now = utcnow()
    db.execute(
        insert(Plan.__table__)
        .values([{**p, "created_at": now} for p in missing])
        .on_conflict_do_nothing(index_elements=["code"])
    )


def _limits(plan: Optional[Plan]) -> dict:
    stored = plan.limits if plan is not None and isinstance(plan.limits, dict) else {}
    return {key: stored.get(key) for key in LIMIT_KEYS}


def list_plans(db: Session) -> list:
    ensure_default_plans(db)
    config = billing_config.load()
    plans = db.query(Plan).filter(Plan.is_public.is_(True)).order_by(Plan.sort_order, Plan.code).all()

    return [
        {
            "code": p.code,
            "name": p.name,
            "limits": _limits(p),
            "purchasable": config.enabled and config.price_id(p.code) is not None,
        }
        for p in plans
    ]


# ============================================================
# SUBSCRIPTION STATE
# ============================================================

def get_subscription(db: Session, company_id: int, lock: bool = False) -> Optional[Subscription]:
    query = db.query(Subscription).filter(Subscription.company_id == company_id)

    if lock:
        # Serialises limit checks and webhook updates for one company (PostgreSQL).
        query = query.with_for_update()

    return query.first()


def start_subscription(db: Session, company_id: int, now: Optional[datetime] = None) -> Subscription:
    """
    The subscription of a newly registered company (same transaction as
    the registration). Billing on: a trial on BILLING_TRIAL_PLAN. Billing
    off: the internal UNLIMITED plan, so switching billing on later never
    locks out companies that registered while it was off.
    """

    config = billing_config.load()
    now = now or utcnow()
    ensure_default_plans(db)

    if config.enabled:
        if db.get(Plan, config.trial_plan) is None:
            raise RuntimeError(f"BILLING_TRIAL_PLAN {config.trial_plan} does not exist in the plans table.")

        subscription = Subscription(
            company_id=company_id,
            plan_code=config.trial_plan,
            status="trialing",
            provider="none",
            trial_ends_at=now + timedelta(days=config.trial_days),
        )
    else:
        subscription = Subscription(company_id=company_id, plan_code=UNLIMITED, status="active", provider="none")

    db.add(subscription)
    db.flush()
    return subscription


def effective_status(subscription: Optional[Subscription], now: Optional[datetime] = None) -> str:
    """
    The stored status, except that our own trial reads 'expired' once it is
    over, and so does a plan paid outside the provider once its paid period
    is over. (Our rows without an end date, such as UNLIMITED, never expire.)
    """

    if subscription is None:
        return "active"

    now = now or utcnow()

    if (
        subscription.status == "trialing"
        and subscription.provider == "none"
        and subscription.trial_ends_at is not None
        and subscription.trial_ends_at <= now
    ):
        return "expired"

    if (
        subscription.status == "active"
        and subscription.provider == "none"
        and subscription.current_period_end is not None
        and subscription.current_period_end <= now
    ):
        return "expired"

    return subscription.status


def is_read_only(subscription: Optional[Subscription], now: Optional[datetime] = None) -> bool:
    """
    expired, paused: read-only. canceled: read-only once the paid period is
    over (a cancellation keeps access until then). trialing, active and
    past_due (the provider is still retrying the payment) can write.
    """

    if subscription is None:
        return False

    now = now or utcnow()
    status = effective_status(subscription, now)

    if status in ("expired", "paused"):
        return True

    if status == "canceled":
        return subscription.current_period_end is None or subscription.current_period_end <= now

    return False


@dataclass(frozen=True)
class Entitlements:
    enforced: bool  # False: billing is off, nothing is limited
    plan_code: str
    plan_name: str
    limits: dict
    status: str
    read_only: bool


def entitlements(db: Session, company_id: int, lock: bool = False) -> Entitlements:
    enforced = enabled()
    subscription = get_subscription(db, company_id, lock=lock)
    plan = db.get(Plan, subscription.plan_code) if subscription is not None else None
    limits = _limits(plan)

    if subscription is None:
        limits = {key: (True if key == "integrations_allowed" else None) for key in LIMIT_KEYS}

    # Paid seats raise the plan's included users.
    seats = subscription.seats if subscription is not None else None

    if seats and limits["max_users"] is not None:
        limits["max_users"] = max(limits["max_users"], seats)

    return Entitlements(
        enforced=enforced,
        plan_code=plan.code if plan is not None else UNLIMITED,
        plan_name=plan.name if plan is not None else "Unlimited (internal)",
        limits=limits,
        status=effective_status(subscription),
        read_only=enforced and is_read_only(subscription),
    )


# ============================================================
# ENFORCEMENT
# ============================================================

def assert_writable(db: Session, company_id: int) -> None:
    """402 when the company's subscription has ended (read-only mode)."""

    if not enabled():
        return

    if is_read_only(get_subscription(db, company_id)):
        raise PaymentRequiredError(READ_ONLY_MESSAGE)


def _current_count(db: Session, company_id: int, key: str) -> int:
    if key == "max_products":
        query = db.query(func.count(Product.id)).filter(Product.company_id == company_id)
    elif key == "max_locations":
        # Inactive locations count too: reactivating one needs no new check.
        query = db.query(func.count(Location.id)).filter(Location.company_id == company_id)
    elif key == "max_users":
        query = db.query(func.count(User.id)).filter(User.company_id == company_id, User.is_active.is_(True))
    else:
        raise ValueError(f"Unknown limit {key}")

    return int(query.scalar() or 0)


def check_limit(db: Session, company_id: int, key: str, adding: int = 1) -> None:
    """
    Before creating `adding` products / locations / active users. Locks the
    subscription row, so two requests cannot both take the last slot
    (PostgreSQL; the lock is held until the caller commits).
    """

    if adding <= 0 or not enabled():
        return

    rights = entitlements(db, company_id, lock=True)

    if rights.read_only:
        raise PaymentRequiredError(READ_ONLY_MESSAGE)

    limit = rights.limits.get(key)

    if limit is None:
        return

    current = _current_count(db, company_id, key)

    if current + adding > limit:
        raise PaymentRequiredError(
            f"Your {rights.plan_name} plan includes up to {limit} {LIMIT_LABELS[key]} and you have {current}"
            f"{f'; this would add {adding}' if adding > 1 else ''}. "
            "The account owner can upgrade the plan under Billing to add more."
        )


def require_feature(db: Session, company_id: int, feature: str = "integrations_allowed") -> None:
    """For plan features such as integrations (none exist yet; future integrations call this)."""

    if not enabled():
        return

    rights = entitlements(db, company_id)

    if rights.read_only:
        raise PaymentRequiredError(READ_ONLY_MESSAGE)

    if not rights.limits.get(feature):
        raise PaymentRequiredError(
            f"Your {rights.plan_name} plan does not include this feature. "
            "The account owner can upgrade the plan under Billing."
        )


# ============================================================
# USAGE METERING
# ============================================================

def increment_usage(db: Session, company_id: int, metric: str, amount: int = 1, now: Optional[datetime] = None) -> int:
    """
    Add to this month's counter in one atomic statement (INSERT .. ON
    CONFLICT DO UPDATE, on PostgreSQL and SQLite) and return the new count.
    Does not commit.
    """

    now = now or utcnow()
    table = UsageCounter.__table__
    count = table.c["count"]
    statement = (
        _insert(db)(table)
        .values(company_id=company_id, period=current_period(now), metric=metric, count=amount, updated_at=now)
    )
    statement = statement.on_conflict_do_update(
        index_elements=["company_id", "period", "metric"],
        set_={"count": count + amount, "updated_at": now},
    ).returning(count)

    return int(db.execute(statement).scalar_one())


def consume_ai_query(db: Session, company_id: int) -> None:
    """Count one AI assistant question; 402 (nothing counted) once the monthly quota is used."""

    if not enabled():
        return

    rights = entitlements(db, company_id)

    if rights.read_only:
        raise PaymentRequiredError(READ_ONLY_MESSAGE)

    used = increment_usage(db, company_id, METRIC_AI_QUERIES)
    limit = rights.limits.get("ai_queries_per_month")

    if limit is not None and used > limit:
        db.rollback()
        raise PaymentRequiredError(
            f"Your {rights.plan_name} plan includes {limit} AI analyst questions a month, and this month's are "
            "used up. The account owner can upgrade the plan under Billing; the allowance resets on the 1st."
        )

    db.commit()


def record_api_call(db: Session, company_id: int) -> None:
    """Count one authenticated API request (called by the audit middleware). Commits."""

    if not enabled():
        return

    increment_usage(db, company_id, METRIC_API_CALLS)
    db.commit()


def usage(db: Session, company_id: int, period: Optional[str] = None) -> dict:
    period = period or current_period()
    rows = dict(
        db.query(UsageCounter.metric, UsageCounter.count)
        .filter(UsageCounter.company_id == company_id, UsageCounter.period == period)
        .all()
    )

    return {
        "period": period,
        "products": _current_count(db, company_id, "max_products"),
        "locations": _current_count(db, company_id, "max_locations"),
        "users": _current_count(db, company_id, "max_users"),
        "ai_queries": int(rows.get(METRIC_AI_QUERIES, 0)),
        "api_calls": int(rows.get(METRIC_API_CALLS, 0)),
    }


# ============================================================
# OWNER ACTIONS (GET /billing, checkout, portal)
# ============================================================

def overview(db: Session, company_id: int) -> dict:
    config = billing_config.load()
    ensure_default_plans(db)
    subscription = get_subscription(db, company_id)
    rights = entitlements(db, company_id)

    return {
        "enabled": config.enabled,
        "provider": config.provider,
        "plan": {"code": rights.plan_code, "name": rights.plan_name, "limits": rights.limits},
        "status": rights.status,
        "read_only": rights.read_only,
        "trial_ends_at": subscription.trial_ends_at if subscription is not None else None,
        "current_period_end": subscription.current_period_end if subscription is not None else None,
        "seats": subscription.seats if subscription is not None else None,
        "has_billing_account": bool(
            subscription is not None
            and subscription.provider == config.provider
            and subscription.provider_customer_id
        ),
        "usage": usage(db, company_id),
        "plans": list_plans(db),
    }


DISABLED = "Billing is not enabled on this installation."


def begin_checkout(db: Session, company_id: int, plan_code: str, seats: int = 1) -> dict:
    """
    A checkout URL for a new subscription, or, when the company already has
    a running provider subscription, a plan change through the provider
    (confirmed later by its webhook). ProviderRequestError -> 502 in the router.
    """

    config = billing_config.load()

    if not config.enabled:
        raise ConflictError(DISABLED)

    ensure_default_plans(db)
    plan = db.get(Plan, plan_code)

    if plan is None or not plan.is_public:
        raise NotFoundError("Unknown plan.")

    price_id = config.price_id(plan.code)

    if price_id is None:
        raise ConflictError(f"The {plan.name} plan cannot be bought online. Please contact us to set it up.")

    subscription = get_subscription(db, company_id, lock=True) or start_subscription(db, company_id)
    provider = get_provider(config)

    if (
        subscription.provider == config.provider
        and subscription.provider_subscription_id
        and subscription.status in LIVE_STATUSES
    ):
        subscription_id = subscription.provider_subscription_id
        db.commit()
        provider.change_plan(subscription_id=subscription_id, price_id=price_id, seats=seats)
        return {"action": "plan_changed", "url": None}

    if not subscription.checkout_ref:
        subscription.checkout_ref = secrets.token_urlsafe(32)

    checkout_ref = subscription.checkout_ref
    customer_id = subscription.provider_customer_id if subscription.provider == config.provider else None
    db.commit()  # the reference must be stored before the customer can pay

    url = provider.create_checkout(
        company_id=company_id, price_id=price_id, seats=seats, checkout_ref=checkout_ref, customer_id=customer_id,
    )
    return {"action": "checkout", "url": url}


def portal_url(db: Session, company_id: int) -> str:
    config = billing_config.load()

    if not config.enabled:
        raise ConflictError(DISABLED)

    subscription = get_subscription(db, company_id)

    if subscription is None or subscription.provider != config.provider or not subscription.provider_customer_id:
        raise ConflictError("There is no billing account yet. Choose a plan first.")

    return get_provider(config).create_portal(
        customer_id=subscription.provider_customer_id, subscription_id=subscription.provider_subscription_id,
    )


# ============================================================
# OPERATOR ACTIONS (scripts/set_plan.py)
# ============================================================

MANUAL_PLAN_ACTION = "BILLING_MANUAL_PLAN"


def find_company(db: Session, ref: str) -> Company:
    """A company by id ("12") or by its exact name."""

    ref = ref.strip()
    company = db.get(Company, int(ref)) if ref.isdigit() else db.query(Company).filter(Company.name == ref).first()

    if company is None:
        raise NotFoundError(f"No company {ref!r}.")

    return company


def set_manual_plan(
    db: Session,
    company_id: int,
    plan_code: str,
    paid_until: date,
    seats: Optional[int] = None,
    note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Subscription:
    """
    Put a company on a plan paid outside the payment provider (bank transfer
    against an invoice), up to and including `paid_until` (UTC). After that
    day the workspace is read-only until the operator extends it or the owner
    buys a plan online. Refused while a provider subscription is running: its
    webhooks would overwrite the plan, and the customer would pay twice.
    Writes an audit log entry and commits.
    """

    config = billing_config.load()

    if not config.enabled:
        raise ConflictError(f"{DISABLED} Plans are not enforced, so there is nothing to set.")

    now = now or utcnow()
    ensure_default_plans(db)

    if db.get(Company, company_id) is None:
        raise NotFoundError(f"No company {company_id}.")

    plan = db.get(Plan, plan_code)

    if plan is None or not plan.is_public:
        choices = ", ".join(p["code"] for p in list_plans(db))
        raise NotFoundError(f"Unknown plan {plan_code!r}. Choose one of: {choices}.")

    ends = datetime.combine(paid_until + timedelta(days=1), time.min)  # the end of the paid day (UTC, naive like utcnow)

    if ends <= now:
        raise ConflictError(f"The paid period must end today or later, not on {paid_until.isoformat()}.")

    if seats is not None and seats < 1:
        raise ConflictError("Seats must be at least 1.")

    subscription = get_subscription(db, company_id, lock=True) or start_subscription(db, company_id, now)

    if subscription.provider != "none" and subscription.provider_subscription_id and subscription.status in LIVE_STATUSES:
        raise ConflictError(
            f"This company has a running {subscription.provider} subscription. Change or cancel it there first."
        )

    before = {
        "plan": subscription.plan_code,
        "status": effective_status(subscription, now),
        "provider": subscription.provider,
        "current_period_end": subscription.current_period_end.isoformat() if subscription.current_period_end else None,
    }

    subscription.provider = "none"
    subscription.provider_subscription_id = None  # an ended provider subscription; its webhooks no longer match
    subscription.plan_code = plan.code
    subscription.status = "active"
    subscription.current_period_end = ends
    subscription.seats = seats

    details = {
        "before": before,
        "after": {"plan": plan.code, "status": "active", "provider": "none", "current_period_end": ends.isoformat(), "seats": seats},
        "note": (note or "")[:500] or None,
    }
    db.add(AuditLog(
        company_id=company_id, user_id=None, action=MANUAL_PLAN_ACTION, method="CLI", path="scripts/set_plan.py",
        details=json.dumps(details), created_at=now,
    ))
    db.commit()
    logger.info("Manual plan set: company=%s plan=%s until=%s", company_id, plan.code, paid_until.isoformat())
    return subscription


# ============================================================
# WEBHOOK EVENTS
# ============================================================

def _bind(db: Session, provider: str, info) -> Optional[Subscription]:
    """The first event of a new provider subscription: prove whose it is."""

    if not info.company_ref or not info.company_ref.isdigit() or not info.checkout_ref:
        return None

    subscription = get_subscription(db, int(info.company_ref), lock=True)

    if subscription is None or not subscription.checkout_ref:
        return None

    if not hmac.compare_digest(subscription.checkout_ref.encode(), info.checkout_ref.encode()):
        return None

    if (
        subscription.provider == provider
        and subscription.provider_customer_id
        and info.customer_id
        and info.customer_id != subscription.provider_customer_id
    ):
        return None

    subscription.provider = provider
    subscription.provider_subscription_id = info.subscription_id
    subscription.checkout_ref = None  # single use: an old checkout cannot bind again
    subscription.last_event_at = None  # ordering starts afresh for the new subscription
    return subscription


def _apply(db: Session, config, provider: str, event: ProviderEvent):
    info = event.subscription

    if info is None:
        return "ignored", None

    subscription = (
        db.query(Subscription)
        .filter(Subscription.provider == provider, Subscription.provider_subscription_id == info.subscription_id)
        .with_for_update()
        .first()
    )

    if subscription is not None:
        if info.company_ref is not None and info.company_ref != str(subscription.company_id):
            logger.warning("Ignored %s event %s: company reference does not match the subscription", provider, event.event_type)
            return "ignored", None

        if subscription.provider_customer_id and info.customer_id and info.customer_id != subscription.provider_customer_id:
            logger.warning("Ignored %s event %s: customer does not match the subscription", provider, event.event_type)
            return "ignored", None
    else:
        subscription = _bind(db, provider, info)

        if subscription is None:
            logger.warning("Ignored %s event %s: no matching subscription", provider, event.event_type)
            return "ignored", None

    if event.occurred_at and subscription.last_event_at and event.occurred_at < subscription.last_event_at:
        return "stale", subscription.company_id

    if info.status:
        subscription.status = info.status

    plan_code = config.plan_for_price(info.price_id)

    if plan_code and db.get(Plan, plan_code) is not None:
        subscription.plan_code = plan_code
    elif info.price_id:
        logger.warning("%s event %s has a price with no plan configured; plan unchanged", provider, event.event_type)

    if info.quantity:
        subscription.seats = info.quantity

    if info.current_period_end:
        subscription.current_period_end = info.current_period_end

    if info.customer_id:
        subscription.provider_customer_id = info.customer_id

    if event.occurred_at:
        subscription.last_event_at = event.occurred_at

    return "applied", subscription.company_id


def apply_provider_event(db: Session, provider: str, event: ProviderEvent) -> str:
    """
    Apply one verified webhook event exactly once. Returns applied, ignored,
    stale (older than one already applied) or duplicate. The event row and
    the subscription change commit together.
    """

    config = billing_config.load()
    seen = (
        db.query(BillingEvent.id)
        .filter(BillingEvent.provider == provider, BillingEvent.event_id == event.event_id)
        .first()
    )

    if seen is not None:
        return "duplicate"

    outcome, company_id = _apply(db, config, provider, event)

    db.add(BillingEvent(
        provider=provider,
        event_id=event.event_id,
        event_type=event.event_type,
        company_id=company_id,
        occurred_at=event.occurred_at,
        outcome=outcome,
    ))

    try:
        db.commit()
    except IntegrityError:
        # The same event delivered twice at once: the other delivery won.
        db.rollback()
        return "duplicate"

    return outcome
