"""
OpenID Connect sign-in (Microsoft Entra ID, Okta, Google Workspace, any
certified OpenID provider): authorization code flow with PKCE (S256), state
and nonce.

    start     a one-time state (sso_events) holding the nonce and the PKCE
              verifier; the browser goes to the provider's
              authorization_endpoint (from its discovery document)
    callback  consumes the state, redeems the code at the token_endpoint
              (client secret + PKCE verifier) and validates the id_token:
              signature against the provider's JWKS (asymmetric algorithms
              only: RS*/PS*/ES*; never "none" or HMAC), iss == the configured
              issuer, aud contains our client_id (azp when there are several
              audiences), exp / iat / nbf within SSO_CLOCK_SKEW_SECONDS, and
              nonce == the one we sent. The nonce is then recorded until the
              token expires, so the same id_token can never be used twice.

JOSE is done by joserfc (the JOSE library of the Authlib project; Authlib's
own authlib.jose is deprecated in its favour) and PKCE by Authlib. Discovery
documents and JWKS are fetched through integrations.http (https only, public
addresses only, size and time limits) and cached for an hour (a JWKS is
re-fetched once when a token names an unknown key id, for key rollover).
"""

import logging
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode, urlsplit

from authlib.oauth2.rfc7636 import create_s256_code_challenge
from joserfc import jwt
from joserfc.errors import InvalidKeyIdError, JoseError
from joserfc.jwk import KeySet
from sqlalchemy.orm import Session

from core import sso
from core.sso import SsoLoginError
from database.models import SsoConfig, User


logger = logging.getLogger("supply_chain_api")

ID_TOKEN_ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")
CACHE_SECONDS = 3600
SCOPES = "openid email profile"

_cache: Dict[Tuple[str, Any], Tuple[float, Any]] = {}


# ============================================================
# HTTP (tests replace _get_json / _post_form)
# ============================================================

def _get_json(url: str) -> Any:
    from integrations import http

    response = http.request("GET", url, allowed_hosts=[urlsplit(url).hostname or ""], retries=1, max_bytes=1024 * 1024)

    if not response.ok:
        raise SsoLoginError("idp_unavailable")

    return response.json()


def _post_form(url: str, form: Dict[str, str]) -> Any:
    from integrations import http

    response = http.request("POST", url, allowed_hosts=[urlsplit(url).hostname or ""], form=form, retries=0,
                            max_bytes=1024 * 1024)

    if not response.ok:
        raise SsoLoginError("token_exchange_failed")

    return response.json()


def forget(config_id: int) -> None:
    """Drop cached discovery / JWKS of a config (after it changes)."""

    for key in [k for k in _cache if k[1] == config_id]:
        _cache.pop(key, None)


def _cached(kind: str, config: SsoConfig, loader, force: bool = False):
    key = (kind, config.id)
    hit = _cache.get(key)

    if hit and not force and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]

    value = loader()
    _cache[key] = (time.monotonic(), value)
    return value


def discovery(config: SsoConfig) -> Dict[str, Any]:
    url = config.discovery_url or config.issuer.rstrip("/") + "/.well-known/openid-configuration"

    def load():
        try:
            document = _get_json(url)
        except SsoLoginError:
            raise
        except Exception as exc:  # network / JSON problems: no details to the browser
            logger.warning("OIDC discovery failed for config %s: %s", config.id, type(exc).__name__)
            raise SsoLoginError("idp_unavailable") from None

        if not isinstance(document, dict) or document.get("issuer") != config.issuer:
            raise SsoLoginError("idp_misconfigured")

        for field in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not isinstance(document.get(field), str) or not document[field].startswith("https://"):
                raise SsoLoginError("idp_misconfigured")

        return document

    return _cached("discovery", config, load)


def _key_set(config: SsoConfig, force: bool = False) -> KeySet:
    def load():
        try:
            data = _get_json(discovery(config)["jwks_uri"])
            return KeySet.import_key_set(data)
        except SsoLoginError:
            raise
        except Exception as exc:
            logger.warning("OIDC JWKS load failed for config %s: %s", config.id, type(exc).__name__)
            raise SsoLoginError("idp_unavailable") from None

    return _cached("jwks", config, load, force=force)


# ============================================================
# FLOW
# ============================================================

def start(db: Session, config: SsoConfig, login_hint: Optional[str], exchange_challenge: Optional[str]) -> str:
    """The provider URL to send the browser to."""

    endpoint = discovery(config)["authorization_endpoint"]
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    state = sso.create_state(db, config, {"nonce": nonce, "verifier": verifier, "challenge": exchange_challenge})
    params = {
        "response_type": "code", "client_id": config.client_id, "redirect_uri": sso.oidc_redirect_uri(),
        "scope": SCOPES, "state": state, "nonce": nonce,
        "code_challenge": create_s256_code_challenge(verifier), "code_challenge_method": "S256",
    }

    if login_hint:
        params["login_hint"] = login_hint

    return endpoint + ("&" if "?" in endpoint else "?") + urlencode(params)


def validate_id_token(
    config: SsoConfig, id_token: str, nonce: str, now: Optional[int] = None,
) -> Dict[str, Any]:
    """The verified claims; SsoLoginError("invalid_token") for anything wrong."""

    if not isinstance(id_token, str) or len(id_token) > 16_384:
        raise SsoLoginError("invalid_token")

    try:
        try:
            token = jwt.decode(id_token, _key_set(config), algorithms=list(ID_TOKEN_ALGORITHMS))
        except InvalidKeyIdError:
            # An unknown key id: the provider may have rolled its keys.
            token = jwt.decode(id_token, _key_set(config, force=True), algorithms=list(ID_TOKEN_ALGORITHMS))

        registry = jwt.JWTClaimsRegistry(
            now=now if now is not None else int(time.time()),
            leeway=sso.clock_skew_seconds(),
            iss={"essential": True, "value": config.issuer},
            aud={"essential": True, "value": config.client_id},
            sub={"essential": True},
            exp={"essential": True},
            iat={"essential": True},
            nonce={"essential": True, "value": nonce},
        )
        registry.validate(token.claims)
    except (JoseError, ValueError, TypeError) as exc:
        logger.warning("OIDC id_token rejected for config %s: %s", config.id, type(exc).__name__)
        raise SsoLoginError("invalid_token") from None

    claims = token.claims
    audiences = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]

    if len(audiences) > 1 and claims.get("azp") != config.client_id:
        raise SsoLoginError("invalid_token")

    return claims


def callback(db: Session, state: Optional[str], code: Optional[str]) -> Tuple[SsoConfig, User, Optional[str]]:
    """(config, user, exchange_challenge) for a valid callback; SsoLoginError otherwise."""

    event = sso.consume(db, "STATE", state)

    if event is None:
        raise SsoLoginError("invalid_state")

    config = sso.active_config(db, event.sso_config_id, ("OIDC",))

    if config is None or config.company_id != event.company_id:
        raise SsoLoginError("invalid_state")

    if not isinstance(code, str) or not 1 <= len(code) <= 4096:
        raise SsoLoginError("missing_code")

    data = event.data or {}

    try:
        secret = sso.client_secret(config)
    except sso.SecretUnreadable:
        raise SsoLoginError("idp_misconfigured") from None

    form = {
        "grant_type": "authorization_code", "code": code, "redirect_uri": sso.oidc_redirect_uri(),
        "client_id": config.client_id, "code_verifier": data.get("verifier", ""),
    }

    if secret:
        form["client_secret"] = secret

    try:
        response = _post_form(discovery(config)["token_endpoint"], form)
    except SsoLoginError:
        raise
    except Exception as exc:
        logger.warning("OIDC token exchange failed for config %s: %s", config.id, type(exc).__name__)
        raise SsoLoginError("token_exchange_failed") from None

    if not isinstance(response, dict):
        raise SsoLoginError("token_exchange_failed")

    claims = validate_id_token(config, response.get("id_token"), data.get("nonce", ""))
    expires = datetime.fromtimestamp(int(claims["exp"]) + sso.clock_skew_seconds(), timezone.utc).replace(tzinfo=None)

    if not sso.remember_once(db, config, "OIDC_NONCE", str(claims["nonce"]), expires):
        raise SsoLoginError("replayed")

    email_claim = (config.attribute_mapping or {}).get("email") or "email"

    if claims.get("email_verified") is False or str(claims.get("email_verified", "")).lower() == "false":
        raise SsoLoginError("email_not_verified")

    user = sso.resolve_user(db, config, claims.get(email_claim))
    return config, user, data.get("challenge")
