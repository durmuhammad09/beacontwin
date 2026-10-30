"""
Single sign-on (3.1): a company's identity providers, its verified email
domains, SSO enforcement and the sign-in bookkeeping shared by OIDC
(core/sso_oidc.py) and SAML (core/sso_saml.py).

Domains
    A company claims an email domain, publishes the TXT record
    _scdt-verification.<domain> = "scdt-verification=<token>" and asks us to
    check it. Only a verified domain routes sign-ins to the company's IdP and
    only users with an email in one of the company's verified domains can be
    signed in by it or provisioned by SCIM. A domain can be verified by one
    company only; public email domains (gmail.com, outlook.com, ...) are
    refused.

Secrets
    OIDC client secrets and TOTP secrets are Fernet tokens (key from
    SSO_ENCRYPTION_KEY, never in the database) over a JSON document that also
    names what they belong to (company, config or user), so a token copied to
    another row does not decrypt there. Rotation as for integrations:
    new key in SSO_ENCRYPTION_KEY, old one(s) in SSO_ENCRYPTION_KEY_OLD.

Enforcement
    While an active config of the company has enforce_sso, password sign-in
    is refused except for break-glass OWNERs (users.sso_break_glass) who have
    TOTP MFA on; they always get the MFA step. Enforcement cannot be switched
    on without an active config and at least one such owner.

Sign-in
    The browser is sent to the IdP with a one-time state (SsoEvent STATE,
    10 minutes). The callback / ACS consumes it, validates the IdP's answer,
    finds the user (never one of another company), then hands the dashboard a
    one-time LOGIN_CODE (60 seconds) in the redirect URL. The dashboard
    exchanges it (POST /auth/sso/exchange) for the normal access + refresh
    tokens, so no token ever appears in a URL. A client that sent an
    exchange_challenge (S256, like PKCE) at the start must present the
    matching verifier, which stops a code from being used in another browser.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence

from cryptography import x509
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import billing
from core.errors import ConflictError, NotFoundError, PaymentRequiredError
from database.models import IDP_ROLES, Company, CompanyDomain, RefreshToken, SsoConfig, SsoEvent, User
from database.session import utcnow


logger = logging.getLogger("supply_chain_api")

MAX_CONFIGS = 5
MAX_DOMAINS = 20
STATE_TTL = timedelta(minutes=10)
LOGIN_CODE_TTL = timedelta(seconds=60)
DEFAULT_CLOCK_SKEW_SECONDS = 120
MAX_CLOCK_SKEW_SECONDS = 300
MAX_CERTIFICATES = 5

# users.password_hash for accounts that only sign in through SSO (SCIM / JIT):
# no password matches it (security.auth_service.authenticate_user).
UNUSABLE_PASSWORD = "!sso-only"  # noqa: S105 - a marker no password can match, not a secret

TXT_RECORD_PREFIX = "_scdt-verification"
TXT_VALUE_PREFIX = "scdt-verification="

# Free / consumer mailbox providers: nobody can prove they own these for a company.
PUBLIC_EMAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com",
    "yahoo.co.uk", "ymail.com", "aol.com", "icloud.com", "me.com", "mac.com", "proton.me", "protonmail.com",
    "pm.me", "gmx.com", "gmx.de", "gmx.net", "web.de", "mail.com", "zoho.com", "yandex.com", "yandex.ru",
    "mail.ru", "qq.com", "163.com", "126.com", "fastmail.com", "hey.com", "tutanota.com", "orange.fr",
    "free.fr", "laposte.net", "t-online.de", "libero.it", "comcast.net", "verizon.net", "att.net",
})

_DOMAIN_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")


class SsoNotConfigured(Exception):
    """SSO_ENCRYPTION_KEY is not set: secrets cannot be stored (HTTP 503)."""


class SecretUnreadable(Exception):
    """A stored secret does not decrypt (wrong / removed key, or copied from another row)."""


class SsoLoginError(Exception):
    """
    A sign-in was refused. code is a short machine-readable reason that is
    safe to put in the dashboard redirect (no personal data, no details).
    """

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# ============================================================
# SETTINGS
# ============================================================

def _key_list() -> List[str]:
    keys = [os.getenv("SSO_ENCRYPTION_KEY", "").strip()]
    keys += [k.strip() for k in os.getenv("SSO_ENCRYPTION_KEY_OLD", "").split(",")]
    return [k for k in keys if k]


def encryption_enabled() -> bool:
    return bool(os.getenv("SSO_ENCRYPTION_KEY", "").strip())


def _url_setting(name: str, default: str) -> str:
    value = (os.getenv(name) or default).strip().rstrip("/")

    if not re.match(r"^https?://[^\s/?#]+(/[^\s?#]*)?$", value):
        raise RuntimeError(f"{name} must be an absolute http(s) URL without query or fragment.")

    return value


def sp_base_url() -> str:
    """The API's public base URL (redirect URIs, SAML entity id and ACS)."""

    return _url_setting("SSO_SP_BASE_URL", "http://localhost:8000")


def dashboard_url() -> str:
    """Where the browser goes after an SSO sign-in (with ?sso_code=... or ?sso_error=...)."""

    return _url_setting("SSO_DASHBOARD_URL", "http://localhost:8501")


def clock_skew_seconds() -> int:
    raw = (os.getenv("SSO_CLOCK_SKEW_SECONDS") or str(DEFAULT_CLOCK_SKEW_SECONDS)).strip()

    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError("SSO_CLOCK_SKEW_SECONDS must be a whole number of seconds.") from None

    if not 0 <= value <= MAX_CLOCK_SKEW_SECONDS:
        raise RuntimeError(f"SSO_CLOCK_SKEW_SECONDS must be between 0 and {MAX_CLOCK_SKEW_SECONDS}.")

    return value


def validate_env() -> None:
    """RuntimeError on a malformed key or setting (the API refuses to start); no key is fine (SSO / MFA off)."""

    for key in _key_list():
        try:
            Fernet(key.encode())
        except (ValueError, TypeError):
            raise RuntimeError(
                "SSO_ENCRYPTION_KEY / SSO_ENCRYPTION_KEY_OLD must be Fernet keys. Generate one with: "
                'py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
            ) from None

    sp_base_url()
    dashboard_url()
    clock_skew_seconds()


def acs_url() -> str:
    return f"{sp_base_url()}/auth/sso/saml/acs"


def oidc_redirect_uri() -> str:
    return f"{sp_base_url()}/auth/sso/oidc/callback"


def sp_entity_id(config_id: int) -> str:
    return f"{sp_base_url()}/auth/sso/saml/{config_id}/metadata"


# ============================================================
# ENCRYPTION (client secrets, TOTP secrets)
# ============================================================

def _fernet() -> MultiFernet:
    if not encryption_enabled():
        raise SsoNotConfigured("Storing SSO and MFA secrets needs SSO_ENCRYPTION_KEY on the server.")

    validate_env()
    return MultiFernet([Fernet(k.encode()) for k in _key_list()])


def encrypt_value(purpose: str, binding: Dict[str, Any], value: str) -> str:
    payload = {"v": 1, "purpose": purpose, "binding": binding, "value": value}
    return _fernet().encrypt(json.dumps(payload, separators=(",", ":")).encode()).decode()


def decrypt_value(purpose: str, binding: Dict[str, Any], token: Optional[str]) -> str:
    if not token:
        raise SecretUnreadable("No secret is stored.")

    try:
        payload = json.loads(_fernet().decrypt(token.encode()))
    except SsoNotConfigured:
        raise SecretUnreadable("SSO_ENCRYPTION_KEY is not set.") from None
    except (InvalidToken, ValueError):
        raise SecretUnreadable("The stored secret cannot be decrypted with the configured key.") from None

    if payload.get("purpose") != purpose or payload.get("binding") != binding or not isinstance(payload.get("value"), str):
        raise SecretUnreadable("The stored secret does not belong here.")

    return payload["value"]


def reencrypt_all(db: Session) -> int:
    """Re-encrypt every stored SSO / MFA secret with the primary key (rotation). Returns how many."""

    fernet = _fernet()
    count = 0

    for row, column in (
        *((c, "client_secret_encrypted") for c in db.query(SsoConfig).filter(SsoConfig.client_secret_encrypted.isnot(None))),
        *((u, "mfa_secret_encrypted") for u in db.query(User).filter(User.mfa_secret_encrypted.isnot(None))),
    ):
        try:
            setattr(row, column, fernet.rotate(getattr(row, column).encode()).decode())
        except InvalidToken:
            raise SecretUnreadable(f"{type(row).__name__} {row.id}: cannot decrypt with the configured keys.") from None

        count += 1

    db.commit()
    return count


def _config_binding(config: SsoConfig) -> dict:
    return {"company_id": config.company_id, "sso_config_id": config.id}


def client_secret(config: SsoConfig) -> Optional[str]:
    if not config.client_secret_encrypted:
        return None

    return decrypt_value("oidc_client_secret", _config_binding(config), config.client_secret_encrypted)


# ============================================================
# DOMAINS
# ============================================================

def normalise_domain(value: str) -> str:
    """Lower-case ASCII (IDNA) domain name; ValueError when it is not a registrable-looking domain."""

    value = (value or "").strip().rstrip(".").lower()

    if value.startswith("@"):
        value = value[1:]

    try:
        value = value.encode("idna").decode("ascii")
    except UnicodeError:
        raise ValueError("Enter a valid domain name, e.g. example.com.") from None

    labels = value.split(".")

    if len(value) > 253 or len(labels) < 2 or not all(_DOMAIN_LABEL.match(label) for label in labels):
        raise ValueError("Enter a valid domain name, e.g. example.com.")

    if labels[-1].isdigit():
        raise ValueError("Enter a domain name, not an IP address.")

    return value


def email_domain(email: str) -> Optional[str]:
    if not isinstance(email, str) or email.count("@") != 1:
        return None

    try:
        return normalise_domain(email.rsplit("@", 1)[1])
    except ValueError:
        return None


def txt_record_name(domain: str) -> str:
    return f"{TXT_RECORD_PREFIX}.{domain}"


def txt_record_value(row: CompanyDomain) -> str:
    return f"{TXT_VALUE_PREFIX}{row.verification_token}"


def _resolve_txt(name: str) -> List[str]:
    """The TXT strings published at name ([] when there are none or DNS fails). Tests replace this."""

    import dns.exception
    import dns.resolver

    try:
        answer = dns.resolver.resolve(name, "TXT", lifetime=5.0)
    except (dns.exception.DNSException, OSError):
        return []

    values = []

    for record in answer:
        values.append(b"".join(record.strings).decode("utf-8", errors="replace"))

    return values


def list_domains(db: Session, company_id: int) -> List[CompanyDomain]:
    return db.query(CompanyDomain).filter(CompanyDomain.company_id == company_id).order_by(CompanyDomain.id).all()


def get_domain(db: Session, company_id: int, domain_id: int) -> CompanyDomain:
    row = db.query(CompanyDomain).filter(CompanyDomain.id == domain_id, CompanyDomain.company_id == company_id).first()

    if row is None:
        raise NotFoundError("Domain not found.")

    return row


def _verified_elsewhere(db: Session, company_id: int, domain: str) -> bool:
    return (
        db.query(CompanyDomain.id)
        .filter(
            CompanyDomain.domain == domain, CompanyDomain.verified_at.isnot(None),
            CompanyDomain.company_id != company_id,
        )
        .first()
        is not None
    )


DOMAIN_TAKEN = "This domain is already verified by another account."


def add_domain(db: Session, company_id: int, user_id: int, domain: str) -> CompanyDomain:
    domain = normalise_domain(domain)

    if domain in PUBLIC_EMAIL_DOMAINS:
        raise ValueError("Public email domains cannot be used for single sign-on.")

    if db.query(CompanyDomain.id).filter(CompanyDomain.company_id == company_id, CompanyDomain.domain == domain).first():
        raise ConflictError("This domain is already added.")

    if db.query(CompanyDomain.id).filter(CompanyDomain.company_id == company_id).count() >= MAX_DOMAINS:
        raise ConflictError(f"A company can have at most {MAX_DOMAINS} domains.")

    if _verified_elsewhere(db, company_id, domain):
        raise ConflictError(DOMAIN_TAKEN)

    row = CompanyDomain(
        company_id=company_id, domain=domain, verification_token=secrets.token_hex(16), created_by=user_id,
    )

    try:
        db.add(row)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError("This domain is already added.") from None

    db.refresh(row)
    return row


def verify_domain(db: Session, company_id: int, domain_id: int) -> CompanyDomain:
    """Check the TXT record; ValueError when it is missing or wrong, ConflictError when another company verified it."""

    row = get_domain(db, company_id, domain_id)

    if row.verified_at is not None:
        return row

    if _verified_elsewhere(db, company_id, row.domain):
        raise ConflictError(DOMAIN_TAKEN)

    expected = txt_record_value(row)
    found = any(
        hmac.compare_digest(value.strip().encode(), expected.encode())
        for value in _resolve_txt(txt_record_name(row.domain))
    )
    row.last_checked_at = utcnow()

    if not found:
        db.commit()
        raise ValueError(
            f"The TXT record {txt_record_name(row.domain)} with value {expected} was not found. "
            "DNS changes can take a while to propagate; try again later."
        )

    row.verified_at = row.last_checked_at

    try:
        db.commit()
    except IntegrityError:
        # Lost a race with another company verifying the same domain.
        db.rollback()
        raise ConflictError(DOMAIN_TAKEN) from None

    db.refresh(row)
    return row


def delete_domain(db: Session, company_id: int, domain_id: int) -> None:
    row = get_domain(db, company_id, domain_id)
    db.delete(row)
    db.commit()


def verified_domains(db: Session, company_id: int) -> List[str]:
    return [
        d for (d,) in db.query(CompanyDomain.domain)
        .filter(CompanyDomain.company_id == company_id, CompanyDomain.verified_at.isnot(None))
    ]


def company_for_domain(db: Session, domain: Optional[str]) -> Optional[int]:
    """The company that verified this domain, if any."""

    if not domain:
        return None

    row = (
        db.query(CompanyDomain.company_id)
        .filter(CompanyDomain.domain == domain, CompanyDomain.verified_at.isnot(None))
        .first()
    )
    return row[0] if row else None


def email_in_verified_domain(db: Session, company_id: int, email: str) -> bool:
    return company_for_domain(db, email_domain(email)) == company_id


# ============================================================
# IDP CONFIGURATIONS
# ============================================================

def _https_url(value: Optional[str], field: str, required: bool) -> Optional[str]:
    value = (value or "").strip()

    if not value:
        if required:
            raise ValueError(f"{field} is required.")
        return None

    if len(value) > 1000 or not re.match(r"^https://[^\s/?#@]+(/[^\s#]*)?$", value):
        raise ValueError(f"{field} must be an https:// URL.")

    return value


def normalise_certificate(value: str) -> str:
    """A PEM certificate (also accepts bare base64 DER, as in SAML metadata); ValueError otherwise."""

    text = (value or "").strip()

    if "-----BEGIN CERTIFICATE-----" not in text:
        body = re.sub(r"\s+", "", text)
        text = "-----BEGIN CERTIFICATE-----\n" + "\n".join(body[i:i + 64] for i in range(0, len(body), 64))
        text += "\n-----END CERTIFICATE-----\n"

    try:
        cert = x509.load_pem_x509_certificate(text.encode())
    except ValueError:
        raise ValueError("idp_certificates must be PEM (or base64) X.509 certificates.") from None

    from cryptography.hazmat.primitives.serialization import Encoding

    return cert.public_bytes(Encoding.PEM).decode()


def _mapping(value: Optional[dict], protocol: str) -> dict:
    mapping = {"email": "email" if protocol == "OIDC" else None}

    for key, item in (value or {}).items():
        if key != "email":
            raise ValueError("attribute_mapping supports the key 'email' only.")

        if item is not None and (not isinstance(item, str) or not 1 <= len(item.strip()) <= 200):
            raise ValueError("attribute_mapping.email must be a claim / attribute name (or null for the SAML NameID).")

        mapping["email"] = item.strip() if isinstance(item, str) else None

    if protocol == "OIDC" and not mapping["email"]:
        raise ValueError("attribute_mapping.email must name the id_token claim holding the email.")

    return mapping


def list_configs(db: Session, company_id: int) -> List[SsoConfig]:
    return db.query(SsoConfig).filter(SsoConfig.company_id == company_id).order_by(SsoConfig.id).all()


def get_config(db: Session, company_id: int, config_id: int) -> SsoConfig:
    row = db.query(SsoConfig).filter(SsoConfig.id == config_id, SsoConfig.company_id == company_id).first()

    if row is None:
        raise NotFoundError("SSO configuration not found.")

    return row


def _apply(config: SsoConfig, data: Dict[str, Any]) -> Optional[str]:
    """Validate and copy fields onto config. Returns a new client secret to encrypt (after flush), if any."""

    if "metadata_xml" in data and data["metadata_xml"]:
        from core import sso_saml

        parsed = sso_saml.parse_idp_metadata(data["metadata_xml"])
        data = {**parsed, **{k: v for k, v in data.items() if v is not None and k != "metadata_xml"}}

    for field in ("name", "issuer", "client_id"):
        if field in data and data[field] is not None:
            setattr(config, field, str(data[field]).strip())

    for field in ("is_active", "jit_provisioning"):
        if data.get(field) is not None:
            setattr(config, field, bool(data[field]))

    if data.get("default_role") is not None:
        if data["default_role"] not in IDP_ROLES:
            raise ValueError("default_role must be VIEWER or ADMIN (an identity provider never grants OWNER).")
        config.default_role = data["default_role"]

    if "attribute_mapping" in data or config.attribute_mapping is None:
        config.attribute_mapping = _mapping(data.get("attribute_mapping"), config.protocol)

    if not config.name or len(config.name) > 100:
        raise ValueError("name is required (at most 100 characters).")

    if not config.issuer or len(config.issuer) > 500:
        raise ValueError("issuer is required (at most 500 characters).")

    secret = None

    if config.protocol == "OIDC":
        _https_url(config.issuer, "issuer", True)

        if "discovery_url" in data:
            config.discovery_url = _https_url(data["discovery_url"], "discovery_url", False)

        if not config.client_id or len(config.client_id) > 255:
            raise ValueError("client_id is required for OIDC.")

        if data.get("client_secret"):
            secret = str(data["client_secret"])

            if len(secret) > 2000:
                raise ValueError("client_secret is too long.")
    else:
        if "idp_sso_url" in data:
            config.idp_sso_url = _https_url(data["idp_sso_url"], "idp_sso_url", True)

        if "idp_certificates" in data and data["idp_certificates"] is not None:
            certs = data["idp_certificates"]

            if isinstance(certs, str):
                certs = [certs]

            if not isinstance(certs, list) or not 1 <= len(certs) <= MAX_CERTIFICATES:
                raise ValueError(f"idp_certificates must hold 1 to {MAX_CERTIFICATES} certificates.")

            config.idp_certificates = [normalise_certificate(c) for c in certs]

        if not config.idp_sso_url:
            raise ValueError("idp_sso_url is required for SAML.")

        if not config.idp_certificates:
            raise ValueError("idp_certificates (the IdP's signing certificate) is required for SAML.")

    return secret


def create_config(db: Session, company_id: int, user_id: int, data: Dict[str, Any]) -> SsoConfig:
    protocol = str(data.get("protocol") or "").upper()

    if protocol not in ("OIDC", "SAML"):
        raise ValueError("protocol must be OIDC or SAML.")

    if db.query(SsoConfig.id).filter(SsoConfig.company_id == company_id).count() >= MAX_CONFIGS:
        raise ConflictError(f"A company can have at most {MAX_CONFIGS} SSO configurations.")

    if protocol == "OIDC" and data.get("client_secret"):
        _fernet()  # SsoNotConfigured before anything is written

    config = SsoConfig(
        company_id=company_id, protocol=protocol, created_by=user_id, is_active=True, default_role="VIEWER",
        jit_provisioning=False, enforce_sso=is_enforced(db, company_id),
    )
    secret = _apply(config, dict(data))

    try:
        db.add(config)
        db.flush()

        if secret is not None:
            config.client_secret_encrypted = encrypt_value("oidc_client_secret", _config_binding(config), secret)

        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError("An SSO configuration with this name already exists.") from None

    db.refresh(config)
    return config


def update_config(db: Session, company_id: int, config_id: int, data: Dict[str, Any]) -> SsoConfig:
    config = get_config(db, company_id, config_id)
    data = {k: v for k, v in data.items() if k != "protocol"}

    if data.get("client_secret"):
        _fernet()

    secret = _apply(config, data)

    if secret is not None:
        config.client_secret_encrypted = encrypt_value("oidc_client_secret", _config_binding(config), secret)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError("An SSO configuration with this name already exists.") from None

    db.refresh(config)
    from core import sso_oidc

    sso_oidc.forget(config.id)
    return config


def delete_config(db: Session, company_id: int, config_id: int) -> None:
    config = get_config(db, company_id, config_id)
    db.delete(config)
    db.commit()


# ============================================================
# ENFORCEMENT AND BREAK-GLASS OWNERS
# ============================================================

def is_enforced(db: Session, company_id: int) -> bool:
    return (
        db.query(SsoConfig.id)
        .filter(SsoConfig.company_id == company_id, SsoConfig.is_active.is_(True), SsoConfig.enforce_sso.is_(True))
        .first()
        is not None
    )


def is_break_glass(user: User) -> bool:
    """May sign in with a password (+ MFA) while SSO is enforced."""

    return bool(user.role == "OWNER" and user.is_active and user.sso_break_glass and user.mfa_enabled_at is not None)


def break_glass_owners(db: Session, company_id: int) -> List[User]:
    return [
        u for u in db.query(User).filter(User.company_id == company_id, User.sso_break_glass.is_(True))
        if is_break_glass(u)
    ]


def password_login_allowed(db: Session, user: User) -> bool:
    return is_break_glass(user) or not is_enforced(db, user.company_id)


def set_enforcement(db: Session, company_id: int, enforce: bool) -> None:
    configs = list_configs(db, company_id)
    was_enforced = is_enforced(db, company_id)

    if enforce:
        if not any(c.is_active for c in configs):
            raise ConflictError("Add and activate an SSO configuration before enforcing SSO.")

        if not break_glass_owners(db, company_id):
            raise ConflictError(
                "Designate at least one break-glass owner with MFA enabled before enforcing SSO "
                "(PUT /sso/break-glass/{user_id})."
            )

    for config in configs:
        config.enforce_sso = bool(enforce)

    if enforce and not was_enforced:
        # Sessions opened with a password end now (everyone signs in again through SSO);
        # break-glass owners keep theirs. Access tokens run out within their lifetime (30 min).
        keep = {u.id for u in break_glass_owners(db, company_id)}
        users = [uid for (uid,) in db.query(User.id).filter(User.company_id == company_id) if uid not in keep]

        if users:
            (
                db.query(RefreshToken)
                .filter(RefreshToken.user_id.in_(users), RefreshToken.revoked_at.is_(None))
                .update({RefreshToken.revoked_at: utcnow()}, synchronize_session=False)
            )

    db.commit()


def assert_break_glass_kept(db: Session, company_id: int, losing_user_id: int) -> None:
    """ConflictError when SSO is enforced and this user is the last usable break-glass owner."""

    if not is_enforced(db, company_id):
        return

    if not [u for u in break_glass_owners(db, company_id) if u.id != losing_user_id]:
        raise ConflictError(
            "SSO is enforced and this is the last break-glass owner with MFA. Designate another one first."
        )


def set_break_glass(db: Session, company_id: int, user_id: int, enabled: bool) -> User:
    user = db.query(User).filter(User.id == user_id, User.company_id == company_id).first()

    if user is None:
        raise NotFoundError("User not found.")

    if enabled:
        if user.role != "OWNER" or not user.is_active:
            raise ValueError("Only an active OWNER can be a break-glass account.")

        if user.mfa_enabled_at is None:
            raise ValueError("The owner must enable MFA (POST /auth/mfa/enroll) before becoming a break-glass account.")
    elif user.sso_break_glass:
        assert_break_glass_kept(db, company_id, user.id)

    user.sso_break_glass = bool(enabled)
    db.commit()
    db.refresh(user)
    return user


# ============================================================
# SIGN-IN BOOKKEEPING (sso_events)
# ============================================================

def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()


def purge_expired(db: Session, now: Optional[datetime] = None) -> None:
    db.query(SsoEvent).filter(SsoEvent.expires_at < (now or utcnow())).delete(synchronize_session=False)


def check_exchange_challenge(value: Optional[str]) -> str:
    """
    Required: the client's S256 challenge binds the one-time login code to the
    browser that started the sign-in, so a code obtained by someone else
    (login CSRF: an attacker's own sign-in sent to a victim) cannot be used.
    """

    if value is None or value == "":
        raise ValueError("exchange_challenge is required (the base64url SHA-256 of a random verifier).")

    if not re.match(r"^[A-Za-z0-9_-]{43}$", value):
        raise ValueError("exchange_challenge must be the base64url SHA-256 of a random verifier (43 characters).")

    return value


def create_state(db: Session, config: SsoConfig, data: Dict[str, Any], now: Optional[datetime] = None) -> str:
    """Store a sign-in in progress; returns the random state (only its digest is stored)."""

    now = now or utcnow()
    purge_expired(db, now)
    state = secrets.token_urlsafe(32)
    db.add(SsoEvent(
        company_id=config.company_id, sso_config_id=config.id, kind="STATE", key=digest(state),
        data=data, expires_at=now + STATE_TTL, created_at=now,
    ))
    db.commit()
    return state


def consume(db: Session, kind: str, value: Optional[str], now: Optional[datetime] = None) -> Optional[SsoEvent]:
    """
    Take a one-time STATE / LOGIN_CODE: the row is deleted, and only the
    request that actually deleted it gets it back (no double use).
    """

    if not isinstance(value, str) or not 20 <= len(value) <= 200:
        return None

    now = now or utcnow()
    row = db.query(SsoEvent).filter(SsoEvent.kind == kind, SsoEvent.key == digest(value)).first()

    if row is None:
        return None

    snapshot = SsoEvent(
        id=row.id, company_id=row.company_id, sso_config_id=row.sso_config_id, kind=row.kind,
        data=dict(row.data or {}), expires_at=row.expires_at,
    )
    deleted = db.query(SsoEvent).filter(SsoEvent.id == row.id).delete(synchronize_session=False)
    db.commit()

    if deleted != 1 or snapshot.expires_at <= now:
        return None

    return snapshot


def remember_once(db: Session, config: SsoConfig, kind: str, value: str, expires_at: datetime) -> bool:
    """Record a used assertion id / nonce; False when it was already used (a replay)."""

    # Called with nothing else pending in the session, so a rollback loses nothing.
    try:
        db.add(SsoEvent(
            company_id=config.company_id, sso_config_id=config.id, kind=kind, key=digest(f"{config.id}:{value}"),
            expires_at=expires_at, created_at=utcnow(),
        ))
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False


def create_login_code(db: Session, config: SsoConfig, user: User, exchange_challenge: Optional[str]) -> str:
    code = secrets.token_urlsafe(32)
    now = utcnow()
    db.add(SsoEvent(
        company_id=config.company_id, sso_config_id=config.id, kind="LOGIN_CODE", key=digest(code),
        data={"user_id": user.id, "challenge": exchange_challenge}, expires_at=now + LOGIN_CODE_TTL, created_at=now,
    ))
    db.commit()
    return code


def exchange_login_code(db: Session, code: str, verifier: Optional[str]) -> Optional[User]:
    """The user a valid, unused login code was issued for (the code is used up either way)."""

    row = consume(db, "LOGIN_CODE", code)

    if row is None:
        return None

    challenge = (row.data or {}).get("challenge")

    # Codes without a challenge (issued before it became required) are refused too.
    if not challenge or not isinstance(verifier, str) or not hmac.compare_digest(s256(verifier), challenge):
        return None

    user = db.get(User, (row.data or {}).get("user_id"))

    if user is None or not user.is_active or user.company_id != row.company_id:
        return None

    company = db.get(Company, user.company_id)
    return user if company is not None and company.is_active else None


# ============================================================
# WHO IS SIGNING IN
# ============================================================

def resolve_user(db: Session, config: SsoConfig, email: Any) -> User:
    """
    The user an IdP-asserted email signs in as. The email must be in one of
    the config's company's verified domains, and an existing user must belong
    to that company (never linked across companies). Unknown users are
    created only with jit_provisioning (default off: SCIM is preferred).
    """

    if not isinstance(email, str) or len(email) > 320:
        raise SsoLoginError("email_missing")

    email = email.strip().lower()

    if not email_in_verified_domain(db, config.company_id, email):
        raise SsoLoginError("domain_not_verified")

    company = db.get(Company, config.company_id)

    if company is None or not company.is_active:
        raise SsoLoginError("account_inactive")

    user = db.query(User).filter(User.email == email).first()

    if user is not None and user.company_id != config.company_id:
        logger.warning("SSO sign-in refused: email belongs to another company (config %s)", config.id)
        raise SsoLoginError("user_not_allowed")

    if user is None:
        if not config.jit_provisioning:
            raise SsoLoginError("user_not_provisioned")

        try:
            billing.check_limit(db, config.company_id, "max_users")
        except PaymentRequiredError:
            raise SsoLoginError("user_limit_reached") from None

        user = User(
            company_id=config.company_id, email=email, password_hash=UNUSABLE_PASSWORD,
            role=config.default_role if config.default_role in IDP_ROLES else "VIEWER", is_active=True,
        )

        try:
            db.add(user)
            db.flush()
        except IntegrityError:
            db.rollback()
            raise SsoLoginError("user_not_allowed") from None

    if not user.is_active:
        raise SsoLoginError("user_inactive")

    user.last_login_at = utcnow()
    db.commit()
    db.refresh(user)
    return user


def discover(db: Session, email: str) -> Optional[SsoConfig]:
    """The active config to use for this email's verified domain (the oldest one), else None."""

    company_id = company_for_domain(db, email_domain(email))

    if company_id is None:
        return None

    return (
        db.query(SsoConfig)
        .filter(SsoConfig.company_id == company_id, SsoConfig.is_active.is_(True))
        .order_by(SsoConfig.id)
        .first()
    )


def active_config(db: Session, config_id: int, protocols: Sequence[str] = ("OIDC", "SAML")) -> Optional[SsoConfig]:
    """A config by id for the public sign-in routes (no company context yet): active ones only."""

    config = db.get(SsoConfig, config_id)

    if config is None or not config.is_active or config.protocol not in protocols:
        return None

    company = db.get(Company, config.company_id)
    return config if company is not None and company.is_active else None
