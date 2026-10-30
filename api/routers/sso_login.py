"""
Public SSO sign-in routes (no JWT: the user is not signed in yet). Each is
authenticated by what it carries: discover reveals only whether an email's
VERIFIED domain has SSO; start and metadata name a config id; the OIDC
callback and the SAML ACS need a one-time state plus a valid IdP answer
(core/sso_oidc.py, core/sso_saml.py); exchange needs a one-time login code.

After a successful callback / ACS the browser is sent to SSO_DASHBOARD_URL
with ?sso_code=<one-time code, 60 s>; the dashboard exchanges it for the
normal tokens with POST /auth/sso/exchange. Failures go there with
?sso_error=<short reason> (no details, no personal data).
"""

from typing import Optional
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from api.schemas import SsoDiscoverOut, SsoDiscoverRequest, SsoExchangeRequest
from core import sso, sso_oidc, sso_saml
from core.sso import SsoLoginError
from database.session import SessionLocal, get_db
from security.audit import create_audit_log
from security.auth_service import issue_tokens
from security.middleware import client_ip, limiter
from security.schemas import TokenResponse, UserResponse


router = APIRouter(prefix="/auth/sso", tags=["sso sign-in"])

MAX_FORM_BYTES = 600 * 1024


def _redirect(url: str, status_code: int = 302) -> RedirectResponse:
    response = RedirectResponse(url, status_code=status_code)
    response.headers["Cache-Control"] = "no-store"
    return response


def _to_dashboard(**params) -> RedirectResponse:
    return _redirect(f"{sso.dashboard_url()}/?{urlencode(params)}", 303)


def _failed(request: Request, reason: str, config_id: Optional[int] = None) -> RedirectResponse:
    create_audit_log(
        action="SSO_LOGIN_FAILED", method=request.method, path=request.url.path[:500], status_code=303,
        ip_address=client_ip(request), details={"reason": reason, "sso_config_id": config_id},
    )
    return _to_dashboard(sso_error=reason)


def _signed_in(request: Request, db: Session, config, user, challenge: Optional[str]) -> RedirectResponse:
    request.state.user_id = user.id
    request.state.company_id = user.company_id
    code = sso.create_login_code(db, config, user, challenge)
    return _to_dashboard(sso_code=code)


@router.post("/discover", response_model=SsoDiscoverOut)
@limiter.limit("10/minute")
def discover(request: Request, payload: SsoDiscoverRequest, db: Session = Depends(get_db)):
    """
    Whether this email's domain signs in with SSO, and where to start. The
    answer depends on the verified domain only, never on whether the email
    (or a user) exists.
    """

    config = sso.discover(db, payload.email)

    if config is None:
        return {"sso": False, "start_url": None}

    return {"sso": True, "start_url": f"{sso.sp_base_url()}/auth/sso/{config.id}/start"}


@router.get("/{config_id}/start")
@limiter.limit("20/minute")
def start(
    request: Request, config_id: int,
    login_hint: Optional[str] = Query(None, max_length=320),
    exchange_challenge: Optional[str] = Query(None, max_length=64),
    db: Session = Depends(get_db),
):
    """Redirect the browser to the identity provider (exchange_challenge: required S256 of the client's verifier)."""

    config = sso.active_config(db, config_id)

    if config is None:
        return _failed(request, "sso_not_available", config_id)

    try:
        challenge = sso.check_exchange_challenge(exchange_challenge)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    try:
        if config.protocol == "OIDC":
            return _redirect(sso_oidc.start(db, config, login_hint, challenge))

        return _redirect(sso_saml.start(db, config, challenge))
    except SsoLoginError as exc:
        return _failed(request, exc.code, config.id)


@router.get("/oidc/callback")
@limiter.limit("20/minute")
def oidc_callback(
    request: Request,
    code: Optional[str] = Query(None, max_length=4096),
    state: Optional[str] = Query(None, max_length=200),
    error: Optional[str] = Query(None, max_length=200),
    db: Session = Depends(get_db),
):
    if error:
        # The IdP refused (user cancelled, not assigned to the app...): use up the state, report generically.
        sso.consume(db, "STATE", state)
        return _failed(request, "idp_error")

    try:
        config, user, challenge = sso_oidc.callback(db, state, code)
    except SsoLoginError as exc:
        return _failed(request, exc.code)

    return _signed_in(request, db, config, user, challenge)


def _acs(request: Request, body: bytes):
    form = parse_qs(body.decode("ascii", errors="replace"), max_num_fields=10)
    saml_response = (form.get("SAMLResponse") or [None])[0]
    relay_state = (form.get("RelayState") or [None])[0]

    with SessionLocal() as db:
        try:
            config, user, challenge = sso_saml.acs(db, saml_response, relay_state)
        except SsoLoginError as exc:
            return _failed(request, exc.code)

        return _signed_in(request, db, config, user, challenge)


@router.post("/saml/acs")
@limiter.limit("20/minute")
async def saml_acs(request: Request):
    """The SAML Assertion Consumer Service (HTTP-POST binding: SAMLResponse + RelayState form fields)."""

    body = await request.body()

    if len(body) > MAX_FORM_BYTES:
        raise HTTPException(status_code=413, detail="SAML response too large.")

    return await run_in_threadpool(_acs, request, body)


@router.get("/saml/{config_id}/metadata")
@limiter.limit("30/minute")
def saml_metadata(request: Request, config_id: int, db: Session = Depends(get_db)):
    """Our service provider metadata for this config (give it to the IdP)."""

    config = sso.active_config(db, config_id, ("SAML",))

    if config is None:
        raise HTTPException(status_code=404, detail="Not found.")

    return Response(content=sso_saml.sp_metadata(config), media_type="application/samlmetadata+xml")


@router.post("/exchange", response_model=TokenResponse)
@limiter.limit("20/minute")
def exchange(request: Request, payload: SsoExchangeRequest, db: Session = Depends(get_db)):
    """Trade the one-time sso_code (+ code_verifier when an exchange_challenge was sent) for tokens."""

    user = sso.exchange_login_code(db, payload.code, payload.code_verifier)

    if user is None:
        raise HTTPException(status_code=401, detail="Sign-in expired. Please sign in again.")

    request.state.user_id = user.id
    request.state.company_id = user.company_id
    tokens = issue_tokens(db, user)
    return TokenResponse(**{**tokens, "user": UserResponse.model_validate(tokens["user"])})
