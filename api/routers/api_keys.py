"""
API key management (OWNER only, signed in; never with an API key itself).
"""

from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from api.schemas import ApiKeyCreate, ApiKeyCreated, ApiKeyOut
from core import api_keys
from database.models import User
from database.session import get_db
from security.dependencies import require_owner
from security.middleware import limiter


router = APIRouter(prefix="/api-keys", tags=["api keys"])


def _out(row, **extra) -> dict:
    return {
        "id": row.id, "name": row.name, "prefix": row.prefix, "scopes": row.scopes,
        "status": api_keys.status_of(row), "created_by": row.created_by, "created_at": row.created_at,
        "last_used_at": row.last_used_at, "expires_at": row.expires_at, "revoked_at": row.revoked_at, **extra,
    }


@router.get("", response_model=List[ApiKeyOut])
@limiter.limit("60/minute")
def list_api_keys(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    return [_out(row) for row in api_keys.list_keys(db, current_user.company_id)]


@router.post("", response_model=ApiKeyCreated, status_code=201)
@limiter.limit("10/minute")
def create_api_key(
    request: Request,
    payload: ApiKeyCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    """The full key is in this response only; store it in your secret manager."""

    try:
        row, key = api_keys.create(
            db, current_user.company_id, current_user.id, payload.name, payload.scopes, payload.expires_in_days
        )
    except api_keys.ApiKeysNotConfigured:
        raise HTTPException(status_code=503, detail="API keys are not enabled on this server (API_KEY_PEPPER).")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return _out(row, key=key)


@router.delete("/{key_id}", response_model=ApiKeyOut)
@limiter.limit("30/minute")
def revoke_api_key(
    request: Request,
    key_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    """Revoke (immediately; the row stays for the audit trail)."""

    return _out(api_keys.revoke(db, current_user.company_id, key_id, current_user.id))
