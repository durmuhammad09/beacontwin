import os
from typing import Optional, Union

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from api.schemas import MfaChallengeOut
from core import email_verification, legal, mfa, password_reset, privacy, sso
from core.email_verification import VerificationError
from database.models import Company, User
from database.session import get_db, utcnow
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
    ForgotPasswordRequest,
    LoginRequest,
    PasswordChange,
    RefreshRequest,
    RegisterRequest,
    ResendVerificationRequest,
    ResetPasswordRequest,
    TokenResponse,
    UserResponse,
    VerificationPending,
    VerifyEmailRequest,
)


router = APIRouter(prefix="/auth", tags=["auth"])


def _token_response(tokens: dict) -> TokenResponse:
    return TokenResponse(
        **{**tokens, "user": UserResponse.model_validate(tokens["user"])}
    )


# 3.12: what a sign-in by an unconfirmed owner gets (after the correct password only): 403 with this code.
EMAIL_UNVERIFIED = {
    "detail": "Verify your email address first. Check your inbox for the link we sent.",
    "code": "email_unverified",
}


def _pending(email: str) -> JSONResponse:
    return JSONResponse(status_code=202, content=VerificationPending(email=email).model_dump())


def _send_verification(request: Request, background: BackgroundTasks, db: Session, user: User, path: str, token: str) -> None:
    """Emails the link after the response (a delivery failure is logged; the owner can resend) and audits it."""

    company = db.get(Company, user.company_id)
    background.add_task(email_verification.send, user.email, company.name if company else "", token)
    create_audit_log(
        company_id=user.company_id, user_id=user.id, action="EMAIL_VERIFICATION_SENT", method="POST",
        path=path, status_code=202, ip_address=client_ip(request),
    )


@router.post(
    "/register", response_model=TokenResponse, status_code=201,
    responses={202: {"model": VerificationPending, "description": "Account created; the email address must be confirmed first (no tokens)."}},
)
@limiter.limit("5/minute")
def register(request: Request, payload: RegisterRequest, background: BackgroundTasks, db: Session = Depends(get_db)):
    """
    201 with tokens, or (3.12, REQUIRE_EMAIL_VERIFICATION=true) 202 {verification_required, email}: a confirmation
    link is emailed and the owner signs in through POST /auth/verify-email. 503 when that email cannot be sent.
    """

    if os.getenv("ALLOW_REGISTRATION", "true").lower() != "true":
        raise HTTPException(status_code=403, detail="Self-registration is disabled.")

    if not payload.accept_terms:
        raise HTTPException(status_code=422, detail="Accept the Terms of Service and Privacy Policy to create an account.")

    verify = email_verification.required()

    # No account nobody could open: without email the link cannot be sent.
    if verify and not email_verification.email_configured():
        raise HTTPException(status_code=503, detail="Sign-up is temporarily unavailable. Please try again later.")

    try:
        user = register_user(
            db=db,
            company_name=payload.company_name,
            email=payload.email,
            password=payload.password,
            verified=not verify,
            terms_version=legal.TERMS_VERSION,
        )
    except RegistrationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    request.state.user_id = user.id
    request.state.company_id = user.company_id

    if not verify:
        return _token_response(issue_tokens(db, user))

    token = email_verification.issue_token(user)
    db.commit()
    _send_verification(request, background, db, user, "/auth/register", token)
    return _pending(user.email)


@router.post("/verify-email", response_model=Union[TokenResponse, MfaChallengeOut])
@limiter.limit("10/minute")
def verify_email(request: Request, payload: VerifyEmailRequest, db: Session = Depends(get_db)):
    """3.12: confirms the address with the emailed one-time token and signs the owner in (the same answers as login)."""

    try:
        user = email_verification.verify(db, payload.token)
    except VerificationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    create_audit_log(
        company_id=user.company_id, user_id=user.id, action="EMAIL_VERIFIED", method="POST",
        path="/auth/verify-email", status_code=200, ip_address=client_ip(request),
    )

    company = db.get(Company, user.company_id)

    if company is None or not company.is_active:
        raise HTTPException(status_code=403, detail="Company account is inactive")

    # The same checks as a password sign-in, in the same order.
    if not sso.password_login_allowed(db, user):
        raise HTTPException(status_code=403, detail="Your company requires single sign-on. Use 'Sign in with SSO'.")

    privacy.check_sign_in(db, user)

    if user.mfa_enabled_at is not None:
        return MfaChallengeOut(mfa_token=mfa.create_mfa_token(user), expires_in=mfa.MFA_TOKEN_MINUTES * 60)

    user.last_login_at = utcnow()
    db.commit()
    request.state.user_id = user.id
    request.state.company_id = user.company_id

    return _token_response(issue_tokens(db, user))


@router.post("/resend-verification", response_model=VerificationPending, status_code=202)
@limiter.limit("3/minute;10/hour")
def resend_verification(
    request: Request, payload: ResendVerificationRequest, background: BackgroundTasks, db: Session = Depends(get_db),
):
    """
    3.12: a new confirmation link. Always the same 202 answer, whether or not the address has an account waiting
    for confirmation (nothing is revealed); at most one email per account per minute.
    """

    email = payload.email.strip().lower()

    if email_verification.email_configured():
        pending = email_verification.resend(db, email)

        if pending is not None:
            _send_verification(request, background, db, pending[0], "/auth/resend-verification", pending[1])

    return _pending(email)


# 3.12: the same answer for every address, so the endpoint never reveals whether an account exists.
RESET_REQUESTED = {"detail": "If an account uses this email address, we sent it a link to set a new password."}


@router.post("/forgot-password", status_code=202)
@limiter.limit("3/minute;10/hour")
def forgot_password(request: Request, payload: ForgotPasswordRequest, background: BackgroundTasks, db: Session = Depends(get_db)):
    """
    3.12: emails a one-time link (WEB_APP_URL/reset-password?token=...) to an active password account; the same 202
    for every address. 503 when this server cannot send email (ask the company owner instead).
    """

    if not email_verification.email_configured():
        raise HTTPException(
            status_code=503,
            detail="Password reset by email is not available yet. Ask your company's owner to set a temporary password.",
        )

    pending = password_reset.request_reset(db, payload.email)

    if pending is not None:
        user, token = pending
        background.add_task(password_reset.send, user.email, token)
        create_audit_log(
            company_id=user.company_id, user_id=user.id, action="PASSWORD_RESET_REQUESTED", method="POST",
            path="/auth/forgot-password", status_code=202, ip_address=client_ip(request),
        )

    return JSONResponse(status_code=202, content=RESET_REQUESTED)


@router.post("/reset-password", status_code=204)
@limiter.limit("10/minute")
def reset_password(request: Request, payload: ResetPasswordRequest, db: Session = Depends(get_db)):
    """3.12: sets the new password with the emailed token (once) and signs out every device; it does not sign in."""

    try:
        user = password_reset.reset(db, payload.token, payload.new_password)
    except password_reset.ResetError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    create_audit_log(
        company_id=user.company_id, user_id=user.id, action="PASSWORD_RESET", method="POST",
        path="/auth/reset-password", status_code=204, ip_address=client_ip(request),
    )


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

    # 3.12: the address is not confirmed yet. Said only after a correct password, like the SSO answer below.
    if user.email_verified_at is None:
        create_audit_log(
            company_id=user.company_id, user_id=user.id, action="LOGIN_EMAIL_UNVERIFIED", method="POST",
            path="/auth/login", status_code=403, ip_address=client_ip(request),
        )
        return JSONResponse(status_code=403, content=EMAIL_UNVERIFIED)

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
