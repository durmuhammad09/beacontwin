from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from core import billing, sso
from database.models import User
from database.session import get_db
from security.auth_service import (
    RegistrationError,
    create_company_user,
    revoke_all_sessions,
)
from security.dependencies import require_admin, require_owner
from security.middleware import limiter
from security.schemas import UserCreate, UserResponse, UserUpdate


router = APIRouter(prefix="/users", tags=["users"])


@router.get("", response_model=List[UserResponse])
@limiter.limit("60/minute")
def list_users(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    return (
        db.query(User)
        .filter(User.company_id == current_user.company_id)
        .order_by(User.id)
        .all()
    )


@router.post("", response_model=UserResponse, status_code=201)
@limiter.limit("20/minute")
def create_user(
    request: Request,
    payload: UserCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    # User management is OWNER-only (ADMIN manages data and settings).
    try:
        return create_company_user(
            db,
            company_id=current_user.company_id,
            email=payload.email,
            password=payload.password,
            role=payload.role,
        )
    except RegistrationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/{user_id}", response_model=UserResponse)
@limiter.limit("20/minute")
def update_user(
    request: Request,
    user_id: int,
    payload: UserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    user = (
        db.query(User)
        .filter(User.id == user_id, User.company_id == current_user.company_id)
        .first()
    )

    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")

    demoting_owner = user.role == "OWNER" and (
        (payload.role is not None and payload.role != "OWNER")
        or payload.is_active is False
    )

    if demoting_owner:
        owners = (
            db.query(User)
            .filter(
                User.company_id == current_user.company_id,
                User.role == "OWNER",
                User.is_active.is_(True),
            )
            .count()
        )

        if owners <= 1:
            raise HTTPException(status_code=400, detail="A company must keep at least one active owner.")

        if user.sso_break_glass:
            # 3.1: with SSO enforced, the last break-glass owner cannot be demoted or deactivated.
            sso.assert_break_glass_kept(db, current_user.company_id, user.id)
            user.sso_break_glass = False

    if payload.is_active and not user.is_active:
        # Reactivating takes a user seat: plan limit (402; no-op when billing is off).
        billing.check_limit(db, current_user.company_id, "max_users")

    if payload.role is not None:
        user.role = payload.role

    if payload.is_active is not None:
        user.is_active = payload.is_active

    db.commit()

    if payload.is_active is False:
        revoke_all_sessions(db, user.id)

    db.refresh(user)
    return user
