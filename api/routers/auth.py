import os
from typing import Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from api.schemas import MfaChallengeOut
from core import mfa, privacy, sso
from database.models import User
from database.session import get_db
from security.audit import create_audit_log
from security.auth_service import (
    RegistrationError,
    authenticate_user,
    issue_tokens,
    register_user,
    revoke_all_sessions,
    revoke_refresh_token,
    rotate_refresh_token,
)
from security.dependencies import get_current_user
from security.jwt import TokenError
from security.middleware import client_ip, limiter
from security.password import hash_password, verify_password
from security.schemas import (
    LoginRequest,
    PasswordChange,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
    UserResponse,
)


router = APIRouter(prefix="/auth", tags=["auth"])


def _token_response(tokens: dict) -> TokenResponse:
    return TokenResponse(
        **{**tokens, "user": UserResponse.model_validate(tokens["user"])}
    )


@router.post("/register", response_model=TokenResponse, status_code=201)
@limiter.limit("5/minute")
def register(request: Request, payload: RegisterRequest, db: Session = Depends(get_db)):
    if os.getenv("ALLOW_REGISTRATION", "true").lower() != "true":
        raise HTTPException(status_code=403, detail="Self-registration is disabled.")

    try:
        user = register_user(
            db=db,
            company_name=payload.company_name,
            email=payload.email,
            password=payload.password,
        )
    except RegistrationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    request.state.user_id = user.id
    request.state.company_id = user.company_id

    return _token_response(issue_tokens(db, user))


@router.post("/login", response_model=Union[TokenResponse, MfaChallengeOut])
@limiter.limit("5/minute")
def login(request: Request, payload: LoginRequest, db: Session = Depends(get_db)):
    """
    Tokens, or (3.1) {mfa_required, mfa_token} when the user has MFA on:
    then POST /auth/mfa/verify with the mfa_token and a code.
    """

    user = authenticate_user(db=db, email=payload.email, password=payload.password)

    if user is None:
        create_audit_log(
            action="LOGIN_FAILED",
            method="POST",
            path="/auth/login",
            status_code=401,
            ip_address=client_ip(request),
            details={"email": payload.email.lower()},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    # SSO enforced (3.1): only break-glass owners with MFA keep password sign-in.
    # Said only after a correct password, so it reveals nothing to a guesser.
    if not sso.password_login_allowed(db, user):
        create_audit_log(
            company_id=user.company_id, user_id=user.id, action="LOGIN_SSO_REQUIRED", method="POST",
            path="/auth/login", status_code=403, ip_address=client_ip(request),
        )
        raise HTTPException(status_code=403, detail="Your company requires single sign-on. Use 'Sign in with SSO'.")

    # 3.2: another region's company, or locked pending deletion (owners excepted): 403 before any MFA step.
    privacy.check_sign_in(db, user)

    if user.mfa_enabled_at is not None:
        return MfaChallengeOut(mfa_token=mfa.create_mfa_token(user), expires_in=mfa.MFA_TOKEN_MINUTES * 60)

    request.state.user_id = user.id
    request.state.company_id = user.company_id

    return _token_response(issue_tokens(db, user))


@router.post("/refresh", response_model=TokenResponse)
@limiter.limit("20/minute")
def refresh(request: Request, payload: RefreshRequest, db: Session = Depends(get_db)):
    try:
        tokens = rotate_refresh_token(db, payload.refresh_token)
    except TokenError:
        raise HTTPException(
            status_code=401,
            detail="Session expired. Please sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    request.state.user_id = tokens["user"].id
    request.state.company_id = tokens["user"].company_id

    return _token_response(tokens)


@router.post("/logout", status_code=204)
@limiter.limit("30/minute")
def logout(
    request: Request,
    payload: Optional[RefreshRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if payload is not None:
        revoke_refresh_token(db, payload.refresh_token, current_user.id)
    else:
        revoke_all_sessions(db, current_user.id)


@router.get("/me", response_model=UserResponse)
@limiter.limit("60/minute")
def me(request: Request, current_user: User = Depends(get_current_user)):
    return current_user


@router.post("/change-password", status_code=204)
@limiter.limit("5/minute")
def change_password(
    request: Request,
    payload: PasswordChange,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not verify_password(payload.current_password, current_user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")

    current_user.password_hash = hash_password(payload.new_password)
    db.commit()

    # Sign out every other session.
    revoke_all_sessions(db, current_user.id)
