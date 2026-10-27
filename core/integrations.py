"""
Integrations: a company's connections to external systems (ERPs, e-commerce
platforms, CSV drop folders). This module is the management side: create,
configure, credentials, delete. The sync itself is core/integration_sync.py;
the connectors are in integrations/.

Credentials
    Stored as a Fernet token (AES-128-CBC + HMAC-SHA256) of a JSON document
    that also names the company and integration it belongs to, so a token
    copied to another row (or tenant) does not decrypt there. The key comes
    from INTEGRATIONS_ENCRYPTION_KEY and is NEVER in the database. Without
    it credentials cannot be stored (IntegrationsNotConfigured, HTTP 503).
    The API only ever says WHICH credential fields are set. Credentials are
    not logged, not put in sync-run errors (values found in a message are
    masked), and integrations are not part of backups.

    Key rotation: put the new key in INTEGRATIONS_ENCRYPTION_KEY and the old
    one(s) in INTEGRATIONS_ENCRYPTION_KEY_OLD (comma separated), restart,
    run `py scripts/rotate_integration_keys.py`, then remove the old key.
    Reading works with any listed key; writing always uses the first.

Settings (integrations.settings, validated here against the connector)
    entities               which entities to sync (default: all the connector has)
    mappings               {entity: {our field: source field}}
    locations              external location ids to include (empty: all)
    sync_interval_minutes  0 (manual only) or 15 to 10080; default 1440 (daily)
    options                the connector's plain options (a folder, an account id)
"""

import json
import logging
import os
from typing import Any, Dict, Iterable, List, Optional

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy import func
from sqlalchemy.orm import Session

from core.errors import ConflictError, NotFoundError
from database.models import Integration, Location, Product, PurchaseOrder, ShopifyEvent, Supplier, SyncRun
from database.session import SessionLocal, utcnow
from integrations import registry
from integrations.base import ENTITIES, Connector, ConnectorError, TestResult


logger = logging.getLogger("supply_chain_worker")

MAX_INTEGRATIONS = 10
MAX_NAME = 100
MAX_CREDENTIAL_LENGTH = 4096
MAX_OPTION_LENGTH = 500
MAX_INCLUDED_LOCATIONS = 500
DEFAULT_INTERVAL_MINUTES = 1440
MIN_INTERVAL_MINUTES, MAX_INTERVAL_MINUTES = 15, 10080
CREDENTIAL_NAMES_KEY = "credential_fields_set"  # in settings: names only, never values


class IntegrationsNotConfigured(Exception):
    """INTEGRATIONS_ENCRYPTION_KEY is not set: credentials cannot be stored (HTTP 503)."""


class CredentialsUnreadable(Exception):
    """The stored credentials do not decrypt (wrong or removed key, or copied from another row)."""


# ============================================================
# ENCRYPTION
# ============================================================

def _key_list() -> List[str]:
    keys = [os.getenv("INTEGRATIONS_ENCRYPTION_KEY", "").strip()]
    keys += [k.strip() for k in os.getenv("INTEGRATIONS_ENCRYPTION_KEY_OLD", "").split(",")]
    return [k for k in keys if k]


def validate_settings() -> None:
    """RuntimeError on a malformed key (the API refuses to start); no key is fine (integrations without secrets)."""

    for key in _key_list():
        try:
            Fernet(key.encode())
        except (ValueError, TypeError):
            raise RuntimeError(
                "INTEGRATIONS_ENCRYPTION_KEY / INTEGRATIONS_ENCRYPTION_KEY_OLD must be Fernet keys. Generate one with: "
                'py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
            ) from None


def encryption_enabled() -> bool:
    return bool(os.getenv("INTEGRATIONS_ENCRYPTION_KEY", "").strip())


def _fernet() -> MultiFernet:
    if not encryption_enabled():
        raise IntegrationsNotConfigured("Storing credentials needs INTEGRATIONS_ENCRYPTION_KEY on the server.")

    validate_settings()
    return MultiFernet([Fernet(k.encode()) for k in _key_list()])


def encrypt_credentials(integration: Integration, credentials: Dict[str, str]) -> str:
    payload = {
        "v": 1, "company_id": integration.company_id, "integration_id": integration.id, "credentials": credentials,
    }
    return _fernet().encrypt(json.dumps(payload, separators=(",", ":")).encode()).decode()


def decrypt_credentials(integration: Integration) -> Dict[str, str]:
    """The credentials as a dict ({} when none are stored). CredentialsUnreadable if they cannot be read."""

    if not integration.credentials_encrypted:
        return {}

    try:
        payload = json.loads(_fernet().decrypt(integration.credentials_encrypted.encode()))
    except IntegrationsNotConfigured:
        raise CredentialsUnreadable("INTEGRATIONS_ENCRYPTION_KEY is not set.") from None
    except (InvalidToken, ValueError):
        raise CredentialsUnreadable("The stored credentials cannot be decrypted with the configured key.") from None

    if payload.get("company_id") != integration.company_id or payload.get("integration_id") != integration.id:
        raise CredentialsUnreadable("The stored credentials do not belong to this integration.")

    credentials = payload.get("credentials")
    return credentials if isinstance(credentials, dict) else {}


def reencrypt_all(db: Session) -> int:
    """Re-encrypt every stored credential with the primary key (rotation). Returns how many."""

    fernet = _fernet()
    count = 0

    for integration in db.query(Integration).filter(Integration.credentials_encrypted.isnot(None)):
        try:
            integration.credentials_encrypted = fernet.rotate(integration.credentials_encrypted.encode()).decode()
        except InvalidToken:
            raise CredentialsUnreadable(f"Integration {integration.id}: cannot decrypt with the configured keys.") from None

        count += 1

    db.commit()
    return count


def redact(message: str, credentials: Optional[Dict[str, str]]) -> str:
    """Mask credential values that appear in a message (connector errors may echo a request)."""

    for value in (credentials or {}).values():
        if isinstance(value, str) and len(value) >= 4:
            message = message.replace(value, "***")

    return message


# ============================================================
# SETTINGS
# ============================================================

def default_settings(connector: type) -> dict:
    return {
        "entities": list(connector.entities()), "mappings": {}, "locations": [],
        "sync_interval_minutes": DEFAULT_INTERVAL_MINUTES, "options": {},
    }


def _text(value: Any, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError(f"{label} must be a text of 1 to {limit} characters without control characters.")

    return value.strip()


def validate_integration_settings(connector: type, raw: Optional[dict]) -> dict:
    """The cleaned settings (defaults filled in), or ValueError naming the bad field."""

    raw = raw or {}

    if not isinstance(raw, dict):
        raise ValueError("settings must be an object.")

    allowed = {"entities", "mappings", "locations", "sync_interval_minutes", "options"}
    unknown = sorted(set(raw) - allowed)

    if unknown:
        raise ValueError(f"Unknown settings: {', '.join(str(u) for u in unknown[:5])}.")

    settings = default_settings(connector)
    supported = connector.entities()

    if "entities" in raw:
        entities = raw["entities"]

        if not isinstance(entities, list) or not entities or any(e not in supported for e in entities):
            raise ValueError(f"entities must be a non-empty list of: {', '.join(supported)}.")

        settings["entities"] = [e for e in ENTITIES if e in entities]

    if "mappings" in raw:
        mappings = raw["mappings"]

        if not isinstance(mappings, dict):
            raise ValueError("mappings must be an object {entity: {our field: source field}}.")

        cleaned = {}

        for entity, fields in mappings.items():
            if entity not in supported:
                raise ValueError(f"mappings: {str(entity)[:40]} is not an entity of this connector ({', '.join(supported)}).")

            declared = {f.name for f in connector.entity_fields[entity]}

            if not isinstance(fields, dict):
                raise ValueError(f"mappings.{entity} must be an object {{our field: source field}}.")

            cleaned[entity] = {}

            for ours, source in fields.items():
                if ours not in declared:
                    raise ValueError(f"mappings.{entity}: {str(ours)[:40]} is not a field (fields: {', '.join(sorted(declared))}).")

                cleaned[entity][ours] = _text(source, f"mappings.{entity}.{ours}", 100)

        settings["mappings"] = cleaned

    if "locations" in raw:
        included = raw["locations"]

        if not isinstance(included, list) or len(included) > MAX_INCLUDED_LOCATIONS:
            raise ValueError(f"locations must be a list of at most {MAX_INCLUDED_LOCATIONS} external location ids.")

        settings["locations"] = sorted({_text(i, "locations[]", 200) for i in included})

    if "sync_interval_minutes" in raw:
        interval = raw["sync_interval_minutes"]

        if isinstance(interval, bool) or not isinstance(interval, int) or not (
            interval == 0 or MIN_INTERVAL_MINUTES <= interval <= MAX_INTERVAL_MINUTES
        ):
            raise ValueError(
                f"sync_interval_minutes must be 0 (manual only) or {MIN_INTERVAL_MINUTES} to {MAX_INTERVAL_MINUTES}."
            )

        settings["sync_interval_minutes"] = interval

    if "options" in raw:
        options = raw["options"]
        declared = {f.name for f in connector.option_fields}

        if not isinstance(options, dict):
            raise ValueError("options must be an object.")

        settings["options"] = {}

        for name, value in options.items():
            if name not in declared:
                raise ValueError(f"options: {str(name)[:40]} is not an option of this connector.")

            settings["options"][name] = _text(value, f"options.{name}", MAX_OPTION_LENGTH)

        connector.validate_options(settings["options"])

    return settings


# ============================================================
# QUERIES
# ============================================================

def source_of(integration: Integration) -> str:
    """The value of `source` on rows this integration creates."""

    return f"{integration.type}:{integration.id}"


def get_integration(db: Session, company_id: int, integration_id: int) -> Integration:
    integration = (
        db.query(Integration)
        .filter(Integration.id == integration_id, Integration.company_id == company_id)
        .first()
    )

    if integration is None:
        raise NotFoundError("Integration not found.")

    return integration


def list_integrations(db: Session, company_id: int) -> List[Integration]:
    return db.query(Integration).filter(Integration.company_id == company_id).order_by(Integration.id).all()


def list_runs(db: Session, company_id: int, integration_id: int, limit: int = 30) -> List[SyncRun]:
    get_integration(db, company_id, integration_id)
    return (
        db.query(SyncRun)
        .filter(SyncRun.company_id == company_id, SyncRun.integration_id == integration_id)
        .order_by(SyncRun.started_at.desc(), SyncRun.id.desc())
        .limit(limit)
        .all()
    )


def last_runs(db: Session, company_id: int, integration_ids: Iterable[int]) -> Dict[int, SyncRun]:
    """The newest run of each integration (one query)."""

    ids = list(integration_ids)

    if not ids:
        return {}

    newest = (
        db.query(SyncRun.integration_id, func.max(SyncRun.id).label("run_id"))
        .filter(SyncRun.company_id == company_id, SyncRun.integration_id.in_(ids))
        .group_by(SyncRun.integration_id)
        .subquery()
    )
    return {
        run.integration_id: run
        for run in db.query(SyncRun).join(newest, SyncRun.id == newest.c.run_id).filter(SyncRun.company_id == company_id)
    }


def connector_class(integration: Integration) -> type:
    return registry.get(integration.type)


def missing_credentials(integration: Integration) -> List[str]:
    """Required credential fields that are not set (by name)."""

    have = set(integration.settings.get(CREDENTIAL_NAMES_KEY, []))
    return [f.name for f in connector_class(integration).credential_fields if f.required and f.name not in have]


def build_connector(integration: Integration, page_size: int = 500) -> Connector:
    """The connector instance, with decrypted credentials (CredentialsUnreadable if they cannot be read)."""

    settings = integration.settings
    company_id, integration_id = integration.company_id, integration.id
    connector = connector_class(integration)(
        company_id=company_id, credentials=decrypt_credentials(integration),
        options=dict(settings.get("options", {})), mappings=dict(settings.get("mappings", {})), page_size=page_size,
    )
    connector.on_credentials_changed = lambda credentials: persist_credentials(company_id, integration_id, credentials)
    return connector


def persist_credentials(company_id: int, integration_id: int, credentials: Dict[str, str]) -> None:
    """
    Store credentials a connector renewed itself (a refreshed token) in its own transaction, so they
    survive a rollback of the sync. Cursors are kept. Never raises: the renewed token still works in memory.
    """

    try:
        with SessionLocal() as db:
            row = db.query(Integration).filter(Integration.id == integration_id, Integration.company_id == company_id).first()

            if row is None:
                return

            row.credentials_encrypted = encrypt_credentials(row, credentials)
            row.credentials_updated_at = utcnow()
            row.settings = {**row.settings, CREDENTIAL_NAMES_KEY: sorted(credentials)}
            db.commit()
    except Exception as exc:  # class name only: never the credentials
        logger.error("Integration %s: renewed credentials could not be stored (%s)", integration_id, type(exc).__name__)


# ============================================================
# MANAGEMENT
# ============================================================

def create(
    db: Session, company_id: int, user_id: Optional[int], type_: str, name: str,
    settings: Optional[dict] = None, credentials: Optional[Dict[str, Any]] = None,
) -> Integration:
    """Create and commit. ValueError (422) for bad input, ConflictError (409) for a duplicate name or the limit."""

    connector = registry.get(type_)

    if not connector.available():
        raise ValueError(f"The {connector.label} connector is not available: {connector.unavailable_reason()}")

    name = _text(name, "name", MAX_NAME)
    cleaned = validate_integration_settings(connector, settings)
    cleaned[CREDENTIAL_NAMES_KEY] = []

    if db.query(func.count(Integration.id)).filter(Integration.company_id == company_id).scalar() >= MAX_INTEGRATIONS:
        raise ConflictError(f"A company can have at most {MAX_INTEGRATIONS} integrations.")

    if db.query(Integration.id).filter(
        Integration.company_id == company_id, func.lower(Integration.name) == name.lower()
    ).first():
        raise ConflictError("An integration with this name already exists.")

    integration = Integration(
        company_id=company_id, type=type_, name=name, status="ACTIVE", settings=cleaned, cursors={}, created_by=user_id,
    )
    db.add(integration)
    db.flush()

    if credentials:
        _store_credentials(integration, connector, credentials)

    db.commit()
    db.refresh(integration)
    return integration


def update(db: Session, company_id: int, integration_id: int, changes: dict) -> Integration:
    integration = get_integration(db, company_id, integration_id)
    connector = connector_class(integration)

    if changes.get("name") is not None:
        name = _text(changes["name"], "name", MAX_NAME)

        if db.query(Integration.id).filter(
            Integration.company_id == company_id, func.lower(Integration.name) == name.lower(),
            Integration.id != integration.id,
        ).first():
            raise ConflictError("An integration with this name already exists.")

        integration.name = name

    if changes.get("status") is not None:
        integration.status = changes["status"]

    if changes.get("settings") is not None:
        previous = integration.settings
        cleaned = validate_integration_settings(connector, changes["settings"])
        cleaned[CREDENTIAL_NAMES_KEY] = previous.get(CREDENTIAL_NAMES_KEY, [])
        # Different mappings or options mean different records: read everything again.
        if (cleaned["mappings"], cleaned["options"]) != (previous.get("mappings"), previous.get("options")):
            integration.cursors = {}

        integration.settings = cleaned

    integration.updated_at = utcnow()
    db.commit()
    db.refresh(integration)
    return integration


def _store_credentials(integration: Integration, connector: type, values: Dict[str, Any]) -> None:
    declared = {f.name for f in connector.credential_fields}

    if not declared:
        raise ValueError("This connector has no credentials.")

    if not isinstance(values, dict) or not values:
        raise ValueError("credentials must be an object {field: value}.")

    try:
        current = decrypt_credentials(integration)
    except CredentialsUnreadable:
        current = {}  # lost key or foreign token: what is sent now replaces it

    for name, value in values.items():
        if name not in declared:
            raise ValueError(f"{str(name)[:40]} is not a credential field of this connector ({', '.join(sorted(declared))}).")

        if value is None or value == "":
            current.pop(name, None)
            continue

        if not isinstance(value, str) or len(value) > MAX_CREDENTIAL_LENGTH or "\x00" in value:
            raise ValueError(f"{name} must be a text of at most {MAX_CREDENTIAL_LENGTH} characters.")

        current[name] = value

    integration.credentials_encrypted = encrypt_credentials(integration, current) if current else None
    integration.credentials_updated_at = utcnow()
    integration.settings = {**integration.settings, CREDENTIAL_NAMES_KEY: sorted(current)}
    integration.cursors = {}  # another account: read everything again
    integration.updated_at = utcnow()


def set_credentials(db: Session, company_id: int, integration_id: int, values: Dict[str, Any]) -> Integration:
    """Set (or, with an empty value, remove) credential fields; the others are kept. Commits."""

    integration = get_integration(db, company_id, integration_id)

    try:
        _store_credentials(integration, connector_class(integration), values)
    except (IntegrationsNotConfigured, ValueError, CredentialsUnreadable):
        db.rollback()
        raise

    db.commit()
    db.refresh(integration)
    return integration


def delete(db: Session, company_id: int, integration_id: int) -> None:
    """
    Delete the integration and its runs. Rows it synced stay (they are the
    company's data) but lose their link to the ERP (source / external_id
    NULL), so a new integration adopts them by code / name.
    """

    integration = get_integration(db, company_id, integration_id)

    if db.query(SyncRun.id).filter(SyncRun.integration_id == integration.id, SyncRun.status == "RUNNING").first():
        raise ConflictError("A sync is running; try again when it has finished.")

    source = source_of(integration)

    for model in (Supplier, Product, Location, PurchaseOrder):
        db.query(model).filter(model.company_id == company_id, model.source == source).update(
            {model.source: None, model.external_id: None}, synchronize_session=False
        )

    db.query(SyncRun).filter(SyncRun.company_id == company_id, SyncRun.integration_id == integration.id).delete(
        synchronize_session=False
    )
    db.query(ShopifyEvent).filter(ShopifyEvent.company_id == company_id, ShopifyEvent.integration_id == integration.id).delete(
        synchronize_session=False
    )
    db.delete(integration)
    db.commit()


def run_test(integration: Integration) -> TestResult:
    """The connector's connection test; never raises (a failure is ok=False with a safe message)."""

    missing = missing_credentials(integration)

    if missing:
        return TestResult(False, f"Credentials are not set: {', '.join(missing)}.")

    try:
        connector = build_connector(integration)
    except CredentialsUnreadable as exc:
        return TestResult(False, str(exc))

    try:
        return connector.test_connection()
    except ConnectorError as exc:
        return TestResult(False, redact(str(exc) or "The connection test failed.", connector.credentials)[:300])
    except Exception as exc:  # class name only: messages could carry data
        logger.error("Connection test of integration %s failed: %s", integration.id, type(exc).__name__)
        return TestResult(False, f"The connection test failed unexpectedly ({type(exc).__name__}).")
