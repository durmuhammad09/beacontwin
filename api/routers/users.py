from typing import List

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core import billing, email_verification, password_reset, sso
from database.models import User
from database.session import get_db
from security.auth_service import (
    RegistrationError,
    create_company_user,
    revoke_all_sessions,
)
from security.audit import create_audit_log
from security.dependencies import require_admin, require_owner
from security.middleware import client_ip, limiter
from security.schemas import TemporaryPasswordOut, UserCreate, UserResponse, UserUpdate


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


def _member(db: Session, owner: User, user_id: int) -> User:
    """Another user of the owner's company (404 for another company's user or an unknown id, 400 for oneself)."""

    user = db.query(User).filter(User.id == user_id, User.company_id == owner.company_id).first()

    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")

    if user.id == owner.id:
        raise HTTPException(status_code=400, detail="Change your own password under My account.")

    if not password_reset.can_reset(user):
        raise HTTPException(status_code=409, detail="This user is inactive or signs in with SSO only.")

    return user


@router.post("/{user_id}/send-password-reset", status_code=202)
@limiter.limit("10/minute")
def send_password_reset(
    request: Request,
    user_id: int,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    """3.12: emails the member a one-time link to set their password (also a way to invite a new user). 503 without SMTP."""

    user = _member(db, current_user, user_id)

    if not email_verification.email_configured():
        raise HTTPException(status_code=503, detail="Email is not set up on this server. Set a temporary password instead.")

    token = password_reset.issue_token(user)
    db.commit()
    background.add_task(password_reset.send, user.email, token, True)
    create_audit_log(
        company_id=current_user.company_id, user_id=current_user.id, action="PASSWORD_RESET_SENT_BY_OWNER",
        method="POST", path=f"/users/{user.id}/send-password-reset", status_code=202, ip_address=client_ip(request),
        details=f"target_user_id={user.id}",
    )
    return JSONResponse(status_code=202, content={"detail": "A link to set a new password was emailed to the user."})


@router.post("/{user_id}/temporary-password", response_model=TemporaryPasswordOut)
@limiter.limit("10/minute")
def set_temporary_password(
    request: Request,
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    """
    3.12: replaces the member's password with a random one, shown once to the owner, and signs the member out of
    every device. For when email is not set up; the member should change it under My account.
    """

    user = _member(db, current_user, user_id)
    temporary = password_reset.temporary_password()
    password_reset.set_password(user, temporary)
    db.commit()
    revoke_all_sessions(db, user.id)
    create_audit_log(
        company_id=current_user.company_id, user_id=current_user.id, action="TEMPORARY_PASSWORD_SET",
        method="POST", path=f"/users/{user.id}/temporary-password", status_code=200, ip_address=client_ip(request),
        details=f"target_user_id={user.id}",
    )
    return {"temporary_password": temporary}
