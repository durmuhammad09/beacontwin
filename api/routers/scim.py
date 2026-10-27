"""
SCIM 2.0 endpoints (/scim/v2) for the identity provider. Authenticated by a
per-company SCIM bearer token (no user session, no API key); everything is
scoped to the token's company. Errors use the SCIM error format. See
core/scim.py.
"""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from core import privacy, scim
from core.errors import AccessRefusedError
from core.scim import ScimError, ScimPrincipal
from database.models import Company
from database.session import get_db
from security.middleware import limiter


router = APIRouter(prefix="/scim/v2", tags=["scim"])

MEDIA_TYPE = "application/scim+json"


def scim_principal(request: Request, db: Session = Depends(get_db)) -> ScimPrincipal:
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")

    if scheme.lower() != "bearer" or not token.strip():
        raise ScimError(401, "A SCIM bearer token is required.")

    principal = scim.authenticate(db, token.strip())

    if principal is None:
        raise ScimError(401, "Invalid, expired or revoked SCIM token.")

    company = db.get(Company, principal.company_id)

    if company is None or not company.is_active:
        raise ScimError(403, "Company account is inactive.")

    # 3.2: another region's company, or locked pending deletion.
    try:
        privacy.check_company_access(company, None, request.method, request.url.path)
    except AccessRefusedError as exc:
        raise ScimError(403, str(exc)) from None

    # Audit (company, no user) and a per-token rate-limit bucket.
    request.state.company_id = principal.company_id
    request.state.api_key_prefix = f"scim:{principal.prefix}"
    return principal


def _json(content: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(content=content, status_code=status_code, media_type=MEDIA_TYPE)


def _body(payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ScimError(400, "The request body must be a JSON object.", "invalidSyntax")

    return payload


# ============================================================
# DISCOVERY
# ============================================================

@router.get("/ServiceProviderConfig")
@limiter.limit("60/minute")
def service_provider_config(request: Request, principal: ScimPrincipal = Depends(scim_principal)):
    return _json(scim.service_provider_config())


@router.get("/ResourceTypes")
@limiter.limit("60/minute")
def resource_types(request: Request, principal: ScimPrincipal = Depends(scim_principal)):
    items = scim.resource_types()
    return _json(scim.list_response(items, len(items), 1))


@router.get("/Schemas")
@limiter.limit("60/minute")
def schemas(request: Request, principal: ScimPrincipal = Depends(scim_principal)):
    items = scim.schemas()
    return _json(scim.list_response(items, len(items), 1))


# ============================================================
# USERS
# ============================================================

@router.get("/Users")
@limiter.limit("300/minute")
def list_users(
    request: Request,
    filter: Optional[str] = Query(None, max_length=500),
    startIndex: Optional[int] = Query(None, ge=1, le=10_000_000),  # noqa: N803 - SCIM parameter name
    count: Optional[int] = Query(None, ge=0, le=10_000),
    principal: ScimPrincipal = Depends(scim_principal),
    db: Session = Depends(get_db),
):
    return _json(scim.list_users(db, principal.company_id, filter, startIndex, count))


@router.get("/Users/{user_id}")
@limiter.limit("300/minute")
def get_user(request: Request, user_id: str, principal: ScimPrincipal = Depends(scim_principal), db: Session = Depends(get_db)):
    return _json(scim.user_resource(db, scim.get_user(db, principal.company_id, user_id)))


@router.post("/Users")
@limiter.limit("120/minute")
def create_user(
    request: Request, payload: Any = Body(...), principal: ScimPrincipal = Depends(scim_principal),
    db: Session = Depends(get_db),
):
    user = scim.create_user(db, principal.company_id, _body(payload))
    return _json(scim.user_resource(db, user), 201)


@router.put("/Users/{user_id}")
@limiter.limit("120/minute")
def replace_user(
    request: Request, user_id: str, payload: Any = Body(...), principal: ScimPrincipal = Depends(scim_principal),
    db: Session = Depends(get_db),
):
    return _json(scim.user_resource(db, scim.replace_user(db, principal.company_id, user_id, _body(payload))))


@router.patch("/Users/{user_id}")
@limiter.limit("120/minute")
def patch_user(
    request: Request, user_id: str, payload: Any = Body(...), principal: ScimPrincipal = Depends(scim_principal),
    db: Session = Depends(get_db),
):
    return _json(scim.user_resource(db, scim.patch_user(db, principal.company_id, user_id, _body(payload))))


@router.delete("/Users/{user_id}", status_code=204)
@limiter.limit("120/minute")
def delete_user(request: Request, user_id: str, principal: ScimPrincipal = Depends(scim_principal), db: Session = Depends(get_db)):
    """Deactivates the user (and revokes every session); the account is kept for its history."""

    scim.deactivate_user(db, principal.company_id, user_id)
    return Response(status_code=204)


# ============================================================
# GROUPS
# ============================================================

@router.get("/Groups")
@limiter.limit("300/minute")
def list_groups(
    request: Request,
    filter: Optional[str] = Query(None, max_length=500),
    startIndex: Optional[int] = Query(None, ge=1, le=10_000_000),  # noqa: N803 - SCIM parameter name
    count: Optional[int] = Query(None, ge=0, le=10_000),
    principal: ScimPrincipal = Depends(scim_principal),
    db: Session = Depends(get_db),
):
    return _json(scim.list_groups(db, principal.company_id, filter, startIndex, count))


@router.get("/Groups/{group_id}")
@limiter.limit("300/minute")
def get_group(request: Request, group_id: str, principal: ScimPrincipal = Depends(scim_principal), db: Session = Depends(get_db)):
    return _json(scim.group_resource(db, scim.get_group(db, principal.company_id, group_id)))


@router.post("/Groups")
@limiter.limit("120/minute")
def create_group(
    request: Request, payload: Any = Body(...), principal: ScimPrincipal = Depends(scim_principal),
    db: Session = Depends(get_db),
):
    group = scim.create_group(db, principal.company_id, _body(payload))
    return _json(scim.group_resource(db, group), 201)


@router.put("/Groups/{group_id}")
@limiter.limit("120/minute")
def replace_group(
    request: Request, group_id: str, payload: Any = Body(...), principal: ScimPrincipal = Depends(scim_principal),
    db: Session = Depends(get_db),
):
    return _json(scim.group_resource(db, scim.replace_group(db, principal.company_id, group_id, _body(payload))))


@router.patch("/Groups/{group_id}")
@limiter.limit("120/minute")
def patch_group(
    request: Request, group_id: str, payload: Any = Body(...), principal: ScimPrincipal = Depends(scim_principal),
    db: Session = Depends(get_db),
):
    return _json(scim.group_resource(db, scim.patch_group(db, principal.company_id, group_id, _body(payload))))


@router.delete("/Groups/{group_id}", status_code=204)
@limiter.limit("120/minute")
def delete_group(request: Request, group_id: str, principal: ScimPrincipal = Depends(scim_principal), db: Session = Depends(get_db)):
    scim.delete_group(db, principal.company_id, group_id)
    return Response(status_code=204)
