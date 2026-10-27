"""
SSO, verified domains, enforcement, break-glass owners, SCIM tokens and SCIM
group -> role mapping. OWNER only, signed in (never with an API key:
security.dependencies blocks /sso for keys). See core/sso.py, core/scim.py.
"""

import hashlib
from typing import List

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from api.schemas import (
    BreakGlassOut,
    BreakGlassUpdate,
    CompanyDomainCreate,
    CompanyDomainOut,
    ScimGroupOut,
    ScimGroupRoleUpdate,
    ScimTokenCreate,
    ScimTokenCreated,
    ScimTokenOut,
    SsoConfigCreate,
    SsoConfigOut,
    SsoConfigUpdate,
    SsoEnforcementOut,
    SsoEnforcementUpdate,
)
from core import scim, sso
from database.models import User
from database.session import get_db
from security.dependencies import require_owner
from security.middleware import limiter


router = APIRouter(prefix="/sso", tags=["sso administration"])


def _fingerprint(pem: str) -> str:
    try:
        der = x509.load_pem_x509_certificate(pem.encode()).public_bytes(Encoding.DER)
    except ValueError:
        return "unreadable"

    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def _config_out(config) -> dict:
    saml = config.protocol == "SAML"
    return {
        "id": config.id, "name": config.name, "protocol": config.protocol, "is_active": config.is_active,
        "enforce_sso": config.enforce_sso, "issuer": config.issuer, "client_id": config.client_id,
        "client_secret_set": bool(config.client_secret_encrypted), "discovery_url": config.discovery_url,
        "idp_sso_url": config.idp_sso_url,
        "idp_certificate_fingerprints": [_fingerprint(c) for c in (config.idp_certificates or [])],
        "attribute_mapping": config.attribute_mapping or {}, "default_role": config.default_role,
        "jit_provisioning": config.jit_provisioning, "created_at": config.created_at, "updated_at": config.updated_at,
        "redirect_uri": None if saml else sso.oidc_redirect_uri(),
        "sp_entity_id": sso.sp_entity_id(config.id) if saml else None,
        "acs_url": sso.acs_url() if saml else None,
        "sp_metadata_url": sso.sp_entity_id(config.id) if saml else None,
        "start_url": f"{sso.sp_base_url()}/auth/sso/{config.id}/start",
    }


def _domain_out(row) -> dict:
    return {
        "id": row.id, "domain": row.domain, "verified": row.verified_at is not None, "verified_at": row.verified_at,
        "last_checked_at": row.last_checked_at, "created_at": row.created_at,
        "txt_record_name": sso.txt_record_name(row.domain), "txt_record_value": sso.txt_record_value(row),
    }


def _token_out(row, **extra) -> dict:
    return {
        "id": row.id, "name": row.name, "prefix": row.prefix, "status": scim.status_of(row),
        "created_by": row.created_by, "created_at": row.created_at, "last_used_at": row.last_used_at,
        "expires_at": row.expires_at, "revoked_at": row.revoked_at, **extra,
    }


def _not_configured() -> HTTPException:
    return HTTPException(status_code=503, detail="SSO secrets cannot be stored: SSO_ENCRYPTION_KEY is not set on the server.")


# ============================================================
# IDP CONFIGURATIONS
# ============================================================

@router.get("/configs", response_model=List[SsoConfigOut])
@limiter.limit("60/minute")
def list_configs(request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    return [_config_out(c) for c in sso.list_configs(db, current_user.company_id)]


@router.post("/configs", response_model=SsoConfigOut, status_code=201)
@limiter.limit("10/minute")
def create_config(
    request: Request, payload: SsoConfigCreate, db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    try:
        config = sso.create_config(db, current_user.company_id, current_user.id, payload.model_dump(exclude_unset=True))
    except sso.SsoNotConfigured:
        raise _not_configured()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return _config_out(config)


@router.get("/configs/{config_id}", response_model=SsoConfigOut)
@limiter.limit("60/minute")
def get_config(request: Request, config_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    return _config_out(sso.get_config(db, current_user.company_id, config_id))


@router.patch("/configs/{config_id}", response_model=SsoConfigOut)
@limiter.limit("20/minute")
def update_config(
    request: Request, config_id: int, payload: SsoConfigUpdate, db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    try:
        config = sso.update_config(db, current_user.company_id, config_id, payload.model_dump(exclude_unset=True))
    except sso.SsoNotConfigured:
        raise _not_configured()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return _config_out(config)


@router.delete("/configs/{config_id}", status_code=204)
@limiter.limit("20/minute")
def delete_config(request: Request, config_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    sso.delete_config(db, current_user.company_id, config_id)


# ============================================================
# DOMAINS
# ============================================================

@router.get("/domains", response_model=List[CompanyDomainOut])
@limiter.limit("60/minute")
def list_domains(request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    return [_domain_out(d) for d in sso.list_domains(db, current_user.company_id)]


@router.post("/domains", response_model=CompanyDomainOut, status_code=201)
@limiter.limit("10/minute")
def add_domain(
    request: Request, payload: CompanyDomainCreate, db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    """Then publish the returned TXT record and call POST /sso/domains/{id}/verify."""

    try:
        return _domain_out(sso.add_domain(db, current_user.company_id, current_user.id, payload.domain))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/domains/{domain_id}/verify", response_model=CompanyDomainOut)
@limiter.limit("10/minute")
def verify_domain(request: Request, domain_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    try:
        return _domain_out(sso.verify_domain(db, current_user.company_id, domain_id))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.delete("/domains/{domain_id}", status_code=204)
@limiter.limit("20/minute")
def delete_domain(request: Request, domain_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    sso.delete_domain(db, current_user.company_id, domain_id)


# ============================================================
# ENFORCEMENT AND BREAK-GLASS OWNERS
# ============================================================

def _enforcement(db: Session, company_id: int) -> dict:
    return {
        "enforced": sso.is_enforced(db, company_id),
        "active_configs": len([c for c in sso.list_configs(db, company_id) if c.is_active]),
        "break_glass_owner_ids": [u.id for u in sso.break_glass_owners(db, company_id)],
    }


@router.get("/enforcement", response_model=SsoEnforcementOut)
@limiter.limit("60/minute")
def get_enforcement(request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    return _enforcement(db, current_user.company_id)


@router.put("/enforcement", response_model=SsoEnforcementOut)
@limiter.limit("10/minute")
def set_enforcement(
    request: Request, payload: SsoEnforcementUpdate, db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    """SSO-only sign-in for everyone except break-glass owners with MFA (needs one, and an active config)."""

    sso.set_enforcement(db, current_user.company_id, payload.enforce)
    return _enforcement(db, current_user.company_id)


@router.put("/break-glass/{user_id}", response_model=BreakGlassOut)
@limiter.limit("10/minute")
def set_break_glass(
    request: Request, user_id: int, payload: BreakGlassUpdate, db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    try:
        user = sso.set_break_glass(db, current_user.company_id, user_id, payload.enabled)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return {"user_id": user.id, "sso_break_glass": user.sso_break_glass, "mfa_enabled": user.mfa_enabled_at is not None}


# ============================================================
# SCIM TOKENS AND GROUP MAPPING
# ============================================================

@router.get("/scim-tokens", response_model=List[ScimTokenOut])
@limiter.limit("60/minute")
def list_scim_tokens(request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    return [_token_out(t) for t in scim.list_tokens(db, current_user.company_id)]


@router.post("/scim-tokens", response_model=ScimTokenCreated, status_code=201)
@limiter.limit("10/minute")
def create_scim_token(
    request: Request, payload: ScimTokenCreate, db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    """The token is in this response only."""

    try:
        row, token = scim.create_token(db, current_user.company_id, current_user.id, payload.name, payload.expires_in_days)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return _token_out(row, token=token, scim_base_url=f"{sso.sp_base_url()}/scim/v2")


@router.post("/scim-tokens/{token_id}/rotate", response_model=ScimTokenCreated, status_code=201)
@limiter.limit("10/minute")
def rotate_scim_token(request: Request, token_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    """Revoke the token and return its replacement."""

    row, token = scim.rotate_token(db, current_user.company_id, token_id, current_user.id)
    return _token_out(row, token=token, scim_base_url=f"{sso.sp_base_url()}/scim/v2")


@router.delete("/scim-tokens/{token_id}", response_model=ScimTokenOut)
@limiter.limit("30/minute")
def revoke_scim_token(request: Request, token_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    return _token_out(scim.revoke_token(db, current_user.company_id, token_id, current_user.id))


@router.get("/scim-groups", response_model=List[ScimGroupOut])
@limiter.limit("60/minute")
def list_scim_groups(request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    return [
        {"id": g.id, "display_name": g.display_name, "external_id": g.external_id, "role": g.role, "members": n}
        for g, n in scim.list_group_rows(db, current_user.company_id)
    ]


@router.patch("/scim-groups/{group_id}", response_model=ScimGroupOut)
@limiter.limit("20/minute")
def map_scim_group(
    request: Request, group_id: int, payload: ScimGroupRoleUpdate, db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    """Map an IdP group to VIEWER / ADMIN (members' roles are updated now). Never OWNER."""

    try:
        group = scim.set_group_role(db, current_user.company_id, group_id, payload.role)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    members = len(scim.current_members(db, group))
    return {"id": group.id, "display_name": group.display_name, "external_id": group.external_id, "role": group.role, "members": members}
