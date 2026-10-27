"""
SCIM 2.0 user provisioning (RFC 7643 / 7644) for identity providers such
as Microsoft Entra ID and Okta.

Authentication
    A per-company bearer token scdt_scim_<prefix>_<secret> created by the
    OWNER (POST /sso/scim-tokens). Only the prefix and the SHA-256 of the
    token are stored (256 random bits need no slow hash, see
    core/api_keys.py); it is shown once. The token acts for its company
    only: every query below filters by the token's company_id.

Users
    userName is the email and must be in one of the company's verified
    domains. Users created by SCIM have no usable password (they sign in
    through SSO). active=false or DELETE deactivates (users are never
    deleted: their history stays attributed): the refresh tokens are revoked
    and, since every request re-reads the user (security.dependencies), any
    access token of the user is refused from the next request on.
    OWNER accounts are read-only through SCIM (managed in the application).

Groups and roles
    Groups pushed by the IdP are stored with their members. The OWNER maps a
    group to VIEWER or ADMIN (PATCH /sso/scim-groups/{id}); SCIM itself can
    never grant OWNER. When a mapped group or its membership changes, each
    affected non-owner member gets ADMIN if one of their groups maps to
    ADMIN, else VIEWER.
"""

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import billing, sso
from core.errors import ConflictError, NotFoundError, PaymentRequiredError
from database.models import IDP_ROLES, RefreshToken, ScimGroup, ScimGroupMember, ScimToken, User
from database.session import utcnow


SCHEMA_USER = "urn:ietf:params:scim:schemas:core:2.0:User"
SCHEMA_GROUP = "urn:ietf:params:scim:schemas:core:2.0:Group"
SCHEMA_LIST = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
SCHEMA_ERROR = "urn:ietf:params:scim:api:messages:2.0:Error"
SCHEMA_PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
SCHEMA_SPC = "urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"
SCHEMA_RESOURCE_TYPE = "urn:ietf:params:scim:schemas:core:2.0:ResourceType"
SCHEMA_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:Schema"

TOKEN_PREFIX = "scdt_scim_"  # noqa: S105 - the public token format marker, not a secret
PREFIX_LENGTH = 12
_TOKEN_PATTERN = re.compile(rf"^{TOKEN_PREFIX}(?P<prefix>[0-9a-f]{{{PREFIX_LENGTH}}})_[A-Za-z0-9_-]{{43}}$")
DEFAULT_EXPIRY_DAYS = 365
MAX_EXPIRY_DAYS = 730
MAX_ACTIVE_TOKENS = 5
LAST_USED_RESOLUTION = timedelta(seconds=60)

DEFAULT_COUNT = 100
MAX_COUNT = 200
MAX_MEMBERS = 5000
MAX_OPERATIONS = 100

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,253}$")
_FILTER = re.compile(r'^\s*([A-Za-z.]+)\s+eq\s+"((?:[^"\\]|\\.)*)"\s*$', re.IGNORECASE)
_MEMBER_PATH = re.compile(r'^members\[\s*value\s+eq\s+"([^"]+)"\s*\]$', re.IGNORECASE)


class ScimError(Exception):
    """An error in the SCIM error format (RFC 7644 section 3.12)."""

    def __init__(self, status: int, detail: str, scim_type: Optional[str] = None):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.scim_type = scim_type

    def body(self) -> dict:
        body = {"schemas": [SCHEMA_ERROR], "status": str(self.status), "detail": self.detail}

        if self.scim_type:
            body["scimType"] = self.scim_type

        return body


# ============================================================
# TOKENS
# ============================================================

def hash_token(token: str) -> str:
    return hashlib.sha256(token.strip().encode("utf-8")).hexdigest()


def parse_prefix(token) -> Optional[str]:
    if not isinstance(token, str) or len(token) > 120:
        return None

    match = _TOKEN_PATTERN.match(token.strip())
    return match.group("prefix") if match else None


def status_of(row: ScimToken, now: Optional[datetime] = None) -> str:
    if row.revoked_at is not None:
        return "REVOKED"

    if row.expires_at is not None and row.expires_at <= (now or utcnow()):
        return "EXPIRED"

    return "ACTIVE"


def create_token(
    db: Session, company_id: int, user_id: int, name: str, expires_in_days: Optional[int] = DEFAULT_EXPIRY_DAYS,
) -> Tuple[ScimToken, str]:
    now = utcnow()
    days = DEFAULT_EXPIRY_DAYS if expires_in_days is None else int(expires_in_days)

    if not 1 <= days <= MAX_EXPIRY_DAYS:
        raise ValueError(f"expires_in_days must be between 1 and {MAX_EXPIRY_DAYS}.")

    active = [t for t in list_tokens(db, company_id) if status_of(t, now) == "ACTIVE"]

    if len(active) >= MAX_ACTIVE_TOKENS:
        raise ConflictError(f"A company can have at most {MAX_ACTIVE_TOKENS} active SCIM tokens. Revoke one first.")

    prefix = secrets.token_hex(PREFIX_LENGTH // 2)
    token = f"{TOKEN_PREFIX}{prefix}_{secrets.token_urlsafe(32)}"
    row = ScimToken(
        company_id=company_id, name=name, prefix=prefix, hashed_token=hash_token(token), created_by=user_id,
        created_at=now, expires_at=now + timedelta(days=days),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, token


def list_tokens(db: Session, company_id: int) -> List[ScimToken]:
    return (
        db.query(ScimToken).filter(ScimToken.company_id == company_id)
        .order_by(ScimToken.created_at.desc(), ScimToken.id.desc()).all()
    )


def get_token(db: Session, company_id: int, token_id: int) -> ScimToken:
    row = db.query(ScimToken).filter(ScimToken.id == token_id, ScimToken.company_id == company_id).first()

    if row is None:
        raise NotFoundError("SCIM token not found.")

    return row


def revoke_token(db: Session, company_id: int, token_id: int, user_id: int) -> ScimToken:
    row = get_token(db, company_id, token_id)

    if row.revoked_at is None:
        row.revoked_at, row.revoked_by = utcnow(), user_id
        db.commit()
        db.refresh(row)

    return row


def rotate_token(db: Session, company_id: int, token_id: int, user_id: int) -> Tuple[ScimToken, str]:
    """Revoke the token and create its replacement (same name), atomically for the caller."""

    old = get_token(db, company_id, token_id)
    revoke_token(db, company_id, token_id, user_id)
    return create_token(db, company_id, user_id, old.name)


@dataclass
class ScimPrincipal:
    company_id: int
    token_id: int
    prefix: str


def authenticate(db: Session, token: Optional[str]) -> Optional[ScimPrincipal]:
    prefix = parse_prefix(token)

    if prefix is None:
        return None

    row = db.query(ScimToken).filter(ScimToken.prefix == prefix).first()

    if row is None or not hmac.compare_digest(row.hashed_token, hash_token(token)) or status_of(row) != "ACTIVE":
        return None

    now = utcnow()

    if row.last_used_at is None or row.last_used_at < now - LAST_USED_RESOLUTION:
        db.query(ScimToken).filter(ScimToken.id == row.id).update({ScimToken.last_used_at: now}, synchronize_session=False)
        db.commit()

    return ScimPrincipal(company_id=row.company_id, token_id=row.id, prefix=row.prefix)


# ============================================================
# HELPERS
# ============================================================

def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value

    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"

    raise ScimError(400, "active must be a boolean.", "invalidValue")


def _iso(moment: Optional[datetime]) -> Optional[str]:
    return moment.replace(microsecond=0).isoformat() + "Z" if moment else None


def _int_id(value: Any) -> Optional[int]:
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return None

    return number if 0 < number < 2**31 else None


def parse_filter(value: Optional[str], allowed: Dict[str, str]) -> Optional[Tuple[str, str]]:
    """(our attribute, value) for `attr eq "value"`; ScimError(400, invalidFilter) for anything else."""

    if value is None or not value.strip():
        return None

    match = _FILTER.match(value)

    if not match or match.group(1).lower() not in allowed:
        raise ScimError(400, "Only the filters " + ", ".join(f'{a} eq "..."' for a in allowed.values()) + " are supported.", "invalidFilter")

    return allowed[match.group(1).lower()], match.group(2).replace('\\"', '"')


def page(start_index: Optional[int], count: Optional[int]) -> Tuple[int, int]:
    start = max(1, int(start_index or 1))
    size = DEFAULT_COUNT if count is None else max(0, min(int(count), MAX_COUNT))
    return start, size


def list_response(resources: List[dict], total: int, start: int) -> dict:
    return {
        "schemas": [SCHEMA_LIST], "totalResults": total, "startIndex": start,
        "itemsPerPage": len(resources), "Resources": resources,
    }


def _location(kind: str, row_id: int) -> str:
    return f"{sso.sp_base_url()}/scim/v2/{kind}/{row_id}"


# ============================================================
# USERS
# ============================================================

def user_resource(db: Session, user: User) -> dict:
    groups = (
        db.query(ScimGroup.id, ScimGroup.display_name)
        .join(ScimGroupMember, (ScimGroupMember.group_id == ScimGroup.id) & (ScimGroupMember.company_id == ScimGroup.company_id))
        .filter(ScimGroupMember.company_id == user.company_id, ScimGroupMember.user_id == user.id)
        .order_by(ScimGroup.id)
        .all()
    )
    resource = {
        "schemas": [SCHEMA_USER], "id": str(user.id), "userName": user.email, "active": bool(user.is_active),
        "emails": [{"value": user.email, "type": "work", "primary": True}],
        "groups": [{"value": str(gid), "display": name, "$ref": _location("Groups", gid)} for gid, name in groups],
        "roles": [{"value": user.role, "primary": True}],
        "meta": {"resourceType": "User", "created": _iso(user.created_at), "location": _location("Users", user.id)},
    }

    if user.scim_external_id:
        resource["externalId"] = user.scim_external_id

    return resource


def list_users(db: Session, company_id: int, filter: Optional[str], start_index: Optional[int], count: Optional[int]) -> dict:
    query = db.query(User).filter(User.company_id == company_id)
    condition = parse_filter(filter, {"username": "userName", "externalid": "externalId", "emails.value": "userName"})

    if condition:
        attr, value = condition
        query = query.filter(User.email == value.strip().lower()) if attr == "userName" else query.filter(User.scim_external_id == value)

    start, size = page(start_index, count)
    total = query.count()
    rows = query.order_by(User.id).offset(start - 1).limit(size).all() if size else []
    return list_response([user_resource(db, u) for u in rows], total, start)


def get_user(db: Session, company_id: int, user_id: Any) -> User:
    number = _int_id(user_id)
    user = db.query(User).filter(User.id == number, User.company_id == company_id).first() if number else None

    if user is None:
        raise ScimError(404, "User not found.")

    return user


def _email_from(body: dict) -> Optional[str]:
    if body.get("userName"):
        return str(body["userName"])

    emails = body.get("emails")

    if isinstance(emails, list) and emails:
        primary = next((e for e in emails if isinstance(e, dict) and e.get("primary")), emails[0])
        return primary.get("value") if isinstance(primary, dict) else None

    return None


def _check_email(db: Session, company_id: int, email: Any, user: Optional[User] = None) -> str:
    if not isinstance(email, str) or not _EMAIL.match(email.strip()):
        raise ScimError(400, "userName must be an email address.", "invalidValue")

    email = email.strip().lower()

    if not sso.email_in_verified_domain(db, company_id, email):
        raise ScimError(400, "userName must be in one of the company's verified domains.", "invalidValue")

    taken = db.query(User.id).filter(User.email == email).first()

    if taken and (user is None or taken[0] != user.id):
        raise ScimError(409, "A user with this userName already exists.", "uniqueness")

    return email


def _guard_owner(user: User) -> None:
    if user.role == "OWNER":
        raise ScimError(403, "OWNER accounts are managed in the application, not through SCIM.", "mutability")


def revoke_sessions(db: Session, user_id: int) -> None:
    (
        db.query(RefreshToken)
        .filter(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .update({RefreshToken.revoked_at: utcnow()}, synchronize_session=False)
    )


def _set_active(db: Session, user: User, active: bool) -> None:
    if active and not user.is_active:
        try:
            billing.check_limit(db, user.company_id, "max_users")
        except PaymentRequiredError as exc:
            raise ScimError(403, str(exc)) from None

    if not active and user.is_active:
        # Effective at once: refresh tokens die now, access tokens on the next request (inactive user).
        revoke_sessions(db, user.id)

    user.is_active = active


def _apply_user(db: Session, company_id: int, user: User, attrs: Dict[str, Any]) -> None:
    for key, value in attrs.items():
        lowered = key.lower()

        if lowered in ("username", "emails"):
            email = value if lowered == "username" else _email_from({"emails": value if isinstance(value, list) else [{"value": value}]})
            new = _check_email(db, company_id, email, user)

            if new != user.email:
                user.email = new
                revoke_sessions(db, user.id)
        elif lowered == "active":
            _set_active(db, user, _bool(value))
        elif lowered == "externalid":
            user.scim_external_id = str(value)[:255] if value not in (None, "") else None
        # Other attributes (name, displayName, title, ...) are not stored and are ignored.


def create_user(db: Session, company_id: int, body: dict) -> User:
    email = _check_email(db, company_id, _email_from(body))
    active = _bool(body.get("active", True))

    if active:
        try:
            billing.check_limit(db, company_id, "max_users")
        except PaymentRequiredError as exc:
            raise ScimError(403, str(exc)) from None

    user = User(
        company_id=company_id, email=email, password_hash=sso.UNUSABLE_PASSWORD, role="VIEWER", is_active=active,
        scim_external_id=(str(body["externalId"])[:255] if body.get("externalId") else None),
    )

    try:
        db.add(user)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ScimError(409, "A user with this userName already exists.", "uniqueness") from None

    db.refresh(user)
    return user


def replace_user(db: Session, company_id: int, user_id: Any, body: dict) -> User:
    user = get_user(db, company_id, user_id)
    _guard_owner(user)
    attrs = {"userName": _email_from(body), "active": body.get("active", True), "externalId": body.get("externalId")}
    _apply_user(db, company_id, user, attrs)
    _commit(db)
    db.refresh(user)
    return user


def _operations(body: dict) -> List[dict]:
    operations = body.get("Operations") if isinstance(body, dict) else None

    if not isinstance(operations, list) or not 1 <= len(operations) <= MAX_OPERATIONS:
        raise ScimError(400, "Operations must be a list of 1 to 100 operations.", "invalidSyntax")

    for operation in operations:
        if not isinstance(operation, dict) or str(operation.get("op", "")).lower() not in ("add", "replace", "remove"):
            raise ScimError(400, "Each operation needs op add, replace or remove.", "invalidSyntax")

    return operations


def patch_user(db: Session, company_id: int, user_id: Any, body: dict) -> User:
    user = get_user(db, company_id, user_id)
    _guard_owner(user)

    for operation in _operations(body):
        op = operation["op"].lower()
        path = operation.get("path")
        value = operation.get("value")

        if op == "remove":
            if isinstance(path, str) and path.lower() == "externalid":
                user.scim_external_id = None
            continue

        if path is None:
            if not isinstance(value, dict):
                raise ScimError(400, "An operation without path needs an object value.", "invalidValue")
            _apply_user(db, company_id, user, value)
        else:
            attribute = str(path).split("[", 1)[0].split(".", 1)[0]

            if attribute.lower() == "emails" and isinstance(value, str):
                value = [{"value": value, "primary": True}]

            _apply_user(db, company_id, user, {attribute: value})

    _commit(db)
    db.refresh(user)
    return user


def deactivate_user(db: Session, company_id: int, user_id: Any) -> None:
    user = get_user(db, company_id, user_id)
    _guard_owner(user)
    _set_active(db, user, False)
    db.commit()


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ScimError(409, "This change conflicts with an existing resource.", "uniqueness") from None


# ============================================================
# GROUPS
# ============================================================

def group_resource(db: Session, group: ScimGroup) -> dict:
    members = (
        db.query(User.id, User.email)
        .join(ScimGroupMember, (ScimGroupMember.user_id == User.id) & (ScimGroupMember.company_id == User.company_id))
        .filter(ScimGroupMember.company_id == group.company_id, ScimGroupMember.group_id == group.id)
        .order_by(User.id)
        .all()
    )
    resource = {
        "schemas": [SCHEMA_GROUP], "id": str(group.id), "displayName": group.display_name,
        "members": [{"value": str(uid), "display": email, "$ref": _location("Users", uid)} for uid, email in members],
        "meta": {"resourceType": "Group", "created": _iso(group.created_at), "location": _location("Groups", group.id)},
    }

    if group.external_id:
        resource["externalId"] = group.external_id

    return resource


def list_groups(db: Session, company_id: int, filter: Optional[str], start_index: Optional[int], count: Optional[int]) -> dict:
    query = db.query(ScimGroup).filter(ScimGroup.company_id == company_id)
    condition = parse_filter(filter, {"displayname": "displayName", "externalid": "externalId"})

    if condition:
        attr, value = condition
        query = query.filter(ScimGroup.display_name == value) if attr == "displayName" else query.filter(ScimGroup.external_id == value)

    start, size = page(start_index, count)
    total = query.count()
    rows = query.order_by(ScimGroup.id).offset(start - 1).limit(size).all() if size else []
    return list_response([group_resource(db, g) for g in rows], total, start)


def get_group(db: Session, company_id: int, group_id: Any) -> ScimGroup:
    number = _int_id(group_id)
    group = db.query(ScimGroup).filter(ScimGroup.id == number, ScimGroup.company_id == company_id).first() if number else None

    if group is None:
        raise ScimError(404, "Group not found.")

    return group


def _member_ids(db: Session, company_id: int, members: Any) -> Set[int]:
    """Ids of the listed members; ScimError when one is not a user of this company (whoever it belongs to)."""

    if members is None:
        return set()

    if not isinstance(members, list) or len(members) > MAX_MEMBERS:
        raise ScimError(400, "members must be a list.", "invalidValue")

    ids = set()

    for member in members:
        number = _int_id(member.get("value") if isinstance(member, dict) else member)

        if number is None:
            raise ScimError(400, "Each member needs the value of a user id.", "invalidValue")

        ids.add(number)

    if ids:
        found = {uid for (uid,) in db.query(User.id).filter(User.company_id == company_id, User.id.in_(ids))}

        if found != ids:
            raise ScimError(400, "A member is not a user of this account.", "invalidValue")

    return ids


def current_members(db: Session, group: ScimGroup) -> Set[int]:
    return {
        uid for (uid,) in db.query(ScimGroupMember.user_id)
        .filter(ScimGroupMember.company_id == group.company_id, ScimGroupMember.group_id == group.id)
    }


def _set_members(db: Session, group: ScimGroup, wanted: Set[int]) -> Set[int]:
    """Make the membership exactly `wanted`; returns the users whose membership changed."""

    current = current_members(db, group)

    for uid in wanted - current:
        db.add(ScimGroupMember(company_id=group.company_id, group_id=group.id, user_id=uid))

    removed = current - wanted

    if removed:
        (
            db.query(ScimGroupMember)
            .filter(
                ScimGroupMember.company_id == group.company_id, ScimGroupMember.group_id == group.id,
                ScimGroupMember.user_id.in_(removed),
            )
            .delete(synchronize_session=False)
        )

    return (wanted - current) | removed


def recompute_roles(db: Session, company_id: int, user_ids: Iterable[int]) -> None:
    """
    The highest role among the user's groups (ADMIN, then BUYER - 3.9), else VIEWER; owners are never
    touched and no group ever grants OWNER.
    """

    ids = set(user_ids)

    if not ids:
        return

    db.flush()
    granted = {}

    for uid, role in (
        db.query(ScimGroupMember.user_id, ScimGroup.role)
        .join(ScimGroup, (ScimGroup.id == ScimGroupMember.group_id) & (ScimGroup.company_id == ScimGroupMember.company_id))
        .filter(ScimGroupMember.company_id == company_id, ScimGroupMember.user_id.in_(ids), ScimGroup.role.in_(("ADMIN", "BUYER")))
    ):
        if granted.get(uid) != "ADMIN":
            granted[uid] = role

    for user in db.query(User).filter(User.company_id == company_id, User.id.in_(ids), User.role != "OWNER"):
        user.role = granted.get(user.id, "VIEWER")


def create_group(db: Session, company_id: int, body: dict) -> ScimGroup:
    name = body.get("displayName")

    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 255:
        raise ScimError(400, "displayName is required.", "invalidValue")

    if db.query(ScimGroup.id).filter(ScimGroup.company_id == company_id, ScimGroup.display_name == name.strip()).first():
        raise ScimError(409, "A group with this displayName already exists.", "uniqueness")

    members = _member_ids(db, company_id, body.get("members"))
    group = ScimGroup(
        company_id=company_id, display_name=name.strip(),
        external_id=str(body["externalId"])[:255] if body.get("externalId") else None,
    )
    db.add(group)
    _commit(db)
    _set_members(db, group, members)
    _commit(db)
    db.refresh(group)
    return group


def replace_group(db: Session, company_id: int, group_id: Any, body: dict) -> ScimGroup:
    group = get_group(db, company_id, group_id)

    if isinstance(body.get("displayName"), str) and body["displayName"].strip():
        group.display_name = body["displayName"].strip()[:255]

    if "externalId" in body:
        group.external_id = str(body["externalId"])[:255] if body.get("externalId") else None

    changed = _set_members(db, group, _member_ids(db, company_id, body.get("members", [])))

    if group.role:
        recompute_roles(db, company_id, changed)

    _commit(db)
    db.refresh(group)
    return group


def patch_group(db: Session, company_id: int, group_id: Any, body: dict) -> ScimGroup:
    group = get_group(db, company_id, group_id)
    members = current_members(db, group)

    for operation in _operations(body):
        op = operation["op"].lower()
        path = operation.get("path")
        value = operation.get("value")
        match = _MEMBER_PATH.match(path or "")

        if path is None and isinstance(value, dict):
            if isinstance(value.get("displayName"), str) and value["displayName"].strip():
                group.display_name = value["displayName"].strip()[:255]
            if "externalId" in value:
                group.external_id = str(value["externalId"])[:255] if value.get("externalId") else None
            if "members" in value:
                ids = _member_ids(db, company_id, value["members"])
                members = ids if op == "replace" else members | ids
        elif match:
            if op != "remove":
                raise ScimError(400, "Only remove is supported on a filtered members path.", "invalidPath")
            members.discard(_int_id(match.group(1)))
        elif (path or "").lower() == "members":
            ids = _member_ids(db, company_id, value) if value is not None else set()

            if op == "add":
                members |= ids
            elif op == "replace":
                members = ids
            else:
                members = members - ids if value is not None else set()
        elif (path or "").lower() == "displayname" and op != "remove":
            if not isinstance(value, str) or not value.strip():
                raise ScimError(400, "displayName must be a non-empty string.", "invalidValue")
            group.display_name = value.strip()[:255]
        elif (path or "").lower() == "externalid":
            group.external_id = str(value)[:255] if op != "remove" and value else None
        else:
            raise ScimError(400, "Unsupported path.", "invalidPath")

    changed = _set_members(db, group, members)

    if group.role:
        recompute_roles(db, company_id, changed)

    _commit(db)
    db.refresh(group)
    return group


def delete_group(db: Session, company_id: int, group_id: Any) -> None:
    group = get_group(db, company_id, group_id)
    members = current_members(db, group)
    mapped = group.role is not None
    db.delete(group)
    db.flush()

    if mapped:
        recompute_roles(db, company_id, members)

    db.commit()


# ============================================================
# OWNER: GROUP -> ROLE MAPPING (/sso/scim-groups)
# ============================================================

def list_group_rows(db: Session, company_id: int) -> List[Tuple[ScimGroup, int]]:
    groups = db.query(ScimGroup).filter(ScimGroup.company_id == company_id).order_by(ScimGroup.display_name).all()
    counts = dict(
        db.query(ScimGroupMember.group_id, func.count())
        .filter(ScimGroupMember.company_id == company_id)
        .group_by(ScimGroupMember.group_id)
        .all()
    )
    return [(g, counts.get(g.id, 0)) for g in groups]


def set_group_role(db: Session, company_id: int, group_id: int, role: Optional[str]) -> ScimGroup:
    group = db.query(ScimGroup).filter(ScimGroup.id == group_id, ScimGroup.company_id == company_id).first()

    if group is None:
        raise NotFoundError("Group not found.")

    if role is not None and role not in IDP_ROLES:
        raise ValueError("role must be VIEWER, ADMIN or null (SCIM never grants OWNER).")

    group.role = role
    recompute_roles(db, company_id, current_members(db, group))
    db.commit()
    db.refresh(group)
    return group


# ============================================================
# DISCOVERY DOCUMENTS
# ============================================================

def service_provider_config() -> dict:
    return {
        "schemas": [SCHEMA_SPC],
        "patch": {"supported": True},
        "bulk": {"supported": False, "maxOperations": 0, "maxPayloadSize": 0},
        "filter": {"supported": True, "maxResults": MAX_COUNT},
        "changePassword": {"supported": False},
        "sort": {"supported": False},
        "etag": {"supported": False},
        "authenticationSchemes": [{
            "type": "oauthbearertoken", "name": "Bearer token", "primary": True,
            "description": "A SCIM token created by the account owner (POST /sso/scim-tokens).",
        }],
        "meta": {"resourceType": "ServiceProviderConfig", "location": f"{sso.sp_base_url()}/scim/v2/ServiceProviderConfig"},
    }


def resource_types() -> List[dict]:
    return [
        {
            "schemas": [SCHEMA_RESOURCE_TYPE], "id": "User", "name": "User", "endpoint": "/Users", "schema": SCHEMA_USER,
            "meta": {"resourceType": "ResourceType", "location": f"{sso.sp_base_url()}/scim/v2/ResourceTypes/User"},
        },
        {
            "schemas": [SCHEMA_RESOURCE_TYPE], "id": "Group", "name": "Group", "endpoint": "/Groups", "schema": SCHEMA_GROUP,
            "meta": {"resourceType": "ResourceType", "location": f"{sso.sp_base_url()}/scim/v2/ResourceTypes/Group"},
        },
    ]


def _attr(name: str, kind: str = "string", **extra) -> dict:
    return {
        "name": name, "type": kind, "multiValued": False, "required": False, "caseExact": False,
        "mutability": "readWrite", "returned": "default", "uniqueness": "none", **extra,
    }


def schemas() -> List[dict]:
    return [
        {
            "schemas": [SCHEMA_SCHEMA], "id": SCHEMA_USER, "name": "User", "description": "User account",
            "attributes": [
                _attr("userName", required=True, uniqueness="server"),
                _attr("active", "boolean"),
                _attr("externalId", caseExact=True),
                _attr("emails", "complex", multiValued=True),
                _attr("groups", "complex", multiValued=True, mutability="readOnly"),
            ],
            "meta": {"resourceType": "Schema", "location": f"{sso.sp_base_url()}/scim/v2/Schemas/{SCHEMA_USER}"},
        },
        {
            "schemas": [SCHEMA_SCHEMA], "id": SCHEMA_GROUP, "name": "Group", "description": "Group",
            "attributes": [
                _attr("displayName", required=True, uniqueness="server"),
                _attr("externalId", caseExact=True),
                _attr("members", "complex", multiValued=True),
            ],
            "meta": {"resourceType": "Schema", "location": f"{sso.sp_base_url()}/scim/v2/Schemas/{SCHEMA_GROUP}"},
        },
    ]
