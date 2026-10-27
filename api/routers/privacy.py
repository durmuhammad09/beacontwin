"""
Privacy (3.2): retention settings, the company data export and account
deletion. See core/privacy.py.

    GET  /privacy/settings               OWNER, ADMIN (read)
    PUT  /privacy/settings               OWNER
    POST /privacy/export                 OWNER: the ZIP itself (streamed from a temporary file)
    GET  /privacy/delete-account         OWNER: deletion status
    POST /privacy/delete-account         OWNER: password (+ MFA code) + "DELETE <company name>"
    POST /privacy/delete-account/cancel  OWNER, during the grace period

Never with an API key (security/dependencies.py blocks /privacy for keys).
"""

import os

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from api.schemas import AccountDeletionOut, AccountDeletionRequest, PrivacySettingsOut, PrivacySettingsUpdate
from core import mfa, privacy, sso
from database.models import Company, User
from database.session import get_db, utcnow
from security.audit import create_audit_log
from security.dependencies import require_admin, require_owner
from security.middleware import client_ip, limiter
from security.password import verify_password


router = APIRouter(prefix="/privacy", tags=["privacy"])


def _settings_view(db: Session, company_id: int) -> PrivacySettingsOut:
    settings = privacy.get_settings(db, company_id)
    company = db.get(Company, company_id)
    return PrivacySettingsOut.model_validate(settings).model_copy(update={
        "region": company.region,
        "minimums": {
            "audit_log_retention_days": privacy.MIN_AUDIT_LOG_DAYS,
            "demand_history_retention_days": privacy.min_demand_history_days(),
            "alert_retention_days": privacy.MIN_ALERT_DAYS,
            "ip_mask_after_days": 1,
        },
    })


def _audit(request: Request, user: User, action: str, status_code: int, details: dict = None) -> None:
    create_audit_log(
        company_id=user.company_id, user_id=user.id, action=action, method=request.method,
        path=request.url.path, status_code=status_code, ip_address=client_ip(request), details=details,
    )


@router.get("/settings", response_model=PrivacySettingsOut)
@limiter.limit("60/minute")
def read_settings(request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_admin)):
    return _settings_view(db, current_user.company_id)


@router.put("/settings", response_model=PrivacySettingsOut)
@limiter.limit("20/minute")
def update_settings(
    request: Request, payload: PrivacySettingsUpdate, db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    try:
        privacy.update_settings(db, current_user.company_id, payload.model_dump(exclude_unset=True), current_user.id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return _settings_view(db, current_user.company_id)


@router.post("/export")
@limiter.limit("3/hour")
def export_company_data(request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    """Every row of the company as a ZIP (JSON + CSV per table, manifest.json). Credentials are never included."""

    path, manifest = privacy.build_export(db, current_user.company_id)
    _audit(request, current_user, "PRIVACY_EXPORT", 200, {
        "tables": len(manifest["tables"]), "rows": sum(manifest["tables"].values()),
    })
    filename = f"company-{current_user.company_id}-export-{utcnow():%Y%m%d-%H%M%S}.zip"
    return FileResponse(
        path, media_type="application/zip", filename=filename,
        headers={"Cache-Control": "no-store"}, background=BackgroundTask(_remove, path),
    )


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:  # removed later by the nightly job (cleanup_stale_exports)
        pass


def _deletion_view(company: Company) -> AccountDeletionOut:
    return AccountDeletionOut(**privacy.deletion_status(company), confirmation_phrase=privacy.confirmation_phrase(company))


@router.get("/delete-account", response_model=AccountDeletionOut)
@limiter.limit("60/minute")
def deletion_status(request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    return _deletion_view(db.get(Company, current_user.company_id))


@router.post("/delete-account", response_model=AccountDeletionOut, status_code=202)
@limiter.limit("5/hour")
def request_deletion(
    request: Request, payload: AccountDeletionRequest, db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    """
    Schedule the deletion of the whole company after the grace period. The
    company is locked at once (only owners can sign in, read, export and
    cancel). Needs the password, the MFA code when MFA is on, and the exact
    confirmation phrase "DELETE <company name>".
    """

    company = db.get(Company, current_user.company_id)

    if payload.confirmation.strip() != privacy.confirmation_phrase(company):
        raise HTTPException(status_code=422, detail='Type the confirmation phrase exactly: "DELETE <company name>".')

    if not verify_password(payload.password, current_user.password_hash):
        _audit(request, current_user, "ACCOUNT_DELETION_REAUTH_FAILED", 400)
        raise HTTPException(status_code=400, detail="Password is incorrect.")

    if current_user.mfa_enabled_at is not None:
        try:
            ok = mfa.verify_second_factor(db, current_user, payload.code, payload.recovery_code)
        except mfa.MfaLocked as exc:
            raise HTTPException(status_code=429, detail=str(exc), headers={"Retry-After": "900"})
        except sso.SecretUnreadable:
            raise HTTPException(status_code=503, detail="MFA is unavailable: the server's SSO_ENCRYPTION_KEY changed or is missing.")

        if not ok:
            _audit(request, current_user, "ACCOUNT_DELETION_REAUTH_FAILED", 400)
            raise HTTPException(status_code=400, detail="The MFA code is not valid.")

    try:
        privacy.schedule_deletion(db, company)
    except privacy.ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    _audit(request, current_user, "ACCOUNT_DELETION_SCHEDULED", 202, {"scheduled_for": company.deletion_scheduled_for})
    return _deletion_view(company)


@router.post("/delete-account/cancel", response_model=AccountDeletionOut)
@limiter.limit("10/minute")
def cancel_deletion(request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    company = db.get(Company, current_user.company_id)

    try:
        privacy.cancel_deletion(db, company)
    except privacy.ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    _audit(request, current_user, "ACCOUNT_DELETION_CANCELLED", 200)
    return _deletion_view(company)
