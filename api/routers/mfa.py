"""
TOTP MFA for the signed-in user (enrol, activate, disable, recovery codes)
and the second sign-in step (POST /auth/mfa/verify). See core/mfa.py.
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from api.schemas import (
    MfaCodeRequest,
    MfaDisableRequest,
    MfaEnrollOut,
    MfaPasswordRequest,
    MfaRecoveryCodesOut,
    MfaRegenerateRequest,
    MfaStatusOut,
    MfaVerifyRequest,
)
from core import mfa, sso
from core.errors import ConflictError
from database.models import Company, User
from database.session import get_db
from security.audit import create_audit_log
from security.auth_service import issue_tokens, revoke_all_sessions
from security.dependencies import get_current_user
from security.middleware import client_ip, limiter
from security.password import verify_password
from security.schemas import TokenResponse, UserResponse


router = APIRouter(prefix="/auth/mfa", tags=["auth"])


def _check_password(user: User, password: str) -> None:
    if not verify_password(password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")


def _second_factor(db: Session, user: User, code, recovery_code) -> bool:
    try:
        return mfa.verify_second_factor(db, user, code, recovery_code)
    except mfa.MfaLocked as exc:
        raise HTTPException(status_code=429, detail=str(exc), headers={"Retry-After": "900"})
    except sso.SecretUnreadable:
        raise HTTPException(status_code=503, detail="MFA is unavailable: the server's SSO_ENCRYPTION_KEY changed or is missing.")


@router.get("", response_model=MfaStatusOut)
@limiter.limit("60/minute")
def mfa_status(request: Request, current_user: User = Depends(get_current_user)):
    return {
        "enabled": current_user.mfa_enabled_at is not None,
        "pending": current_user.mfa_enabled_at is None and bool(current_user.mfa_secret_encrypted),
        "recovery_codes_remaining": mfa.remaining_recovery_codes(current_user),
        "sso_break_glass": bool(current_user.sso_break_glass),
    }


@router.post("/enroll", response_model=MfaEnrollOut)
@limiter.limit("5/minute")
def enroll(
    request: Request, payload: MfaPasswordRequest, db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """A new secret (shown once). MFA is on only after POST /auth/mfa/activate with a first code."""

    _check_password(current_user, payload.password)

    try:
        secret, uri = mfa.enroll(db, current_user)
    except sso.SsoNotConfigured:
        raise HTTPException(status_code=503, detail="MFA is not enabled on this server (SSO_ENCRYPTION_KEY).")

    return {"secret": secret, "otpauth_uri": uri}


@router.post("/activate", response_model=MfaRecoveryCodesOut)
@limiter.limit("10/minute")
def activate(
    request: Request, payload: MfaCodeRequest, db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Turn MFA on with a first code from the app; returns 10 single-use recovery codes, once."""

    try:
        codes = mfa.activate(db, current_user, payload.code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except sso.SecretUnreadable:
        raise HTTPException(status_code=503, detail="MFA is unavailable: the server's SSO_ENCRYPTION_KEY changed or is missing.")

    # Every other session was opened without the second factor: no refresh token survives. Access tokens
    # run out on their own (at most JWT_ACCESS_TOKEN_EXPIRE_MINUTES), so this caller can save the codes.
    revoke_all_sessions(db, current_user.id, end_access_tokens=False)
    return {"recovery_codes": codes}


@router.post("/disable", status_code=204)
@limiter.limit("5/minute")
def disable(
    request: Request, payload: MfaDisableRequest, db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Needs the password and a current code (or a recovery code)."""

    _check_password(current_user, payload.password)

    if not _second_factor(db, current_user, payload.code, payload.recovery_code):
        raise HTTPException(status_code=400, detail="The code is not valid.")

    try:
        mfa.disable(db, current_user)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    revoke_all_sessions(db, current_user.id)


@router.post("/recovery-codes", response_model=MfaRecoveryCodesOut)
@limiter.limit("5/minute")
def regenerate_recovery_codes(
    request: Request, payload: MfaRegenerateRequest, db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Replace all recovery codes (the old ones stop working)."""

    _check_password(current_user, payload.password)

    if current_user.mfa_enabled_at is None:
        raise HTTPException(status_code=409, detail="MFA is not enabled.")

    if not _second_factor(db, current_user, payload.code, None):
        raise HTTPException(status_code=400, detail="The code is not valid.")

    return {"recovery_codes": mfa.regenerate_recovery_codes(db, current_user)}


@router.post("/verify", response_model=TokenResponse)
@limiter.limit("10/minute")
def verify(request: Request, payload: MfaVerifyRequest, db: Session = Depends(get_db)):
    """The second sign-in step: the mfa_token from POST /auth/login plus a code or a recovery code."""

    user = mfa.user_for_mfa_token(db, payload.mfa_token)

    if user is None:
        raise HTTPException(status_code=401, detail="Sign-in expired. Please sign in again.")

    company = db.get(Company, user.company_id)

    if company is None or not company.is_active or not sso.password_login_allowed(db, user):
        raise HTTPException(status_code=401, detail="Sign-in expired. Please sign in again.")

    if not _second_factor(db, user, payload.code, payload.recovery_code):
        create_audit_log(
            company_id=user.company_id, user_id=user.id, action="MFA_FAILED", method="POST", path="/auth/mfa/verify",
            status_code=401, ip_address=client_ip(request),
        )
        raise HTTPException(status_code=401, detail="The code is not valid.")

    request.state.user_id = user.id
    request.state.company_id = user.company_id
    tokens = issue_tokens(db, user)
    return TokenResponse(**{**tokens, "user": UserResponse.model_validate(tokens["user"])})
