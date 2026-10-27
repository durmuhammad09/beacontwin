"""
SAML 2.0 sign-in (any SAML IdP: Entra ID, Okta, Google Workspace, ADFS,
Ping, ...): SP-initiated, AuthnRequest by HTTP-Redirect, Response by
HTTP-POST to our ACS.

The XML signature is verified by signxml (lxml + cryptography; no hand-made
crypto) against the IdP certificate(s) configured for the company, never a
certificate sent inside the message. Defences, in order:

  * size cap; XML parsed with no DTDs, no entity expansion and no network
    access (a DOCTYPE is refused outright: XXE / billion laughs);
  * exactly one Assertion in the whole document and no EncryptedAssertion,
    so a signed assertion cannot be wrapped next to an injected one;
  * the signature must be a direct child of the Response or of that one
    Assertion and reference it (expect_references=1); everything that follows
    is read ONLY from the element signxml returns as signed (signature
    wrapping);
  * RSA / ECDSA with SHA-256 or better only (no SHA-1, no HMAC);
  * Status Success, Issuer == the configured IdP entity id, Destination and
    Recipient == our ACS URL, Audience == our SP entity id, NotBefore /
    NotOnOrAfter / SubjectConfirmationData NotOnOrAfter within
    SSO_CLOCK_SKEW_SECONDS, a bearer SubjectConfirmation;
  * InResponseTo must match the AuthnRequest we sent for this RelayState
    (unsolicited / IdP-initiated responses are refused), the state is
    single-use, and the assertion ID is remembered until it expires
    (replay).
"""

import base64
import logging
import secrets
import zlib
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode
from xml.sax.saxutils import escape, quoteattr

from lxml import etree
from signxml import SignatureConfiguration, XMLVerifier
from signxml.algorithms import DigestAlgorithm, SignatureMethod
from signxml.exceptions import InvalidInput, InvalidSignature
from sqlalchemy.orm import Session

from core import sso
from core.sso import SsoLoginError
from database.models import SsoConfig, User
from database.session import utcnow


logger = logging.getLogger("supply_chain_api")

NS = {
    "samlp": "urn:oasis:names:tc:SAML:2.0:protocol",
    "saml": "urn:oasis:names:tc:SAML:2.0:assertion",
    "ds": "http://www.w3.org/2000/09/xmldsig#",
    "md": "urn:oasis:names:tc:SAML:2.0:metadata",
}
SUCCESS = "urn:oasis:names:tc:SAML:2.0:status:Success"
BEARER = "urn:oasis:names:tc:SAML:2.0:cm:bearer"
EMAIL_FORMAT = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
POST_BINDING = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"
REDIRECT_BINDING = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect"

MAX_RESPONSE_BYTES = 512 * 1024
MAX_METADATA_BYTES = 1024 * 1024

SIGNATURE_METHODS = frozenset({
    SignatureMethod.RSA_SHA256, SignatureMethod.RSA_SHA384, SignatureMethod.RSA_SHA512,
    SignatureMethod.ECDSA_SHA256, SignatureMethod.ECDSA_SHA384, SignatureMethod.ECDSA_SHA512,
    SignatureMethod.SHA256_RSA_MGF1, SignatureMethod.SHA384_RSA_MGF1, SignatureMethod.SHA512_RSA_MGF1,
})
DIGEST_ALGORITHMS = frozenset({DigestAlgorithm.SHA256, DigestAlgorithm.SHA384, DigestAlgorithm.SHA512})


def _q(prefix: str, tag: str) -> str:
    return f"{{{NS[prefix]}}}{tag}"


def _parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, dtd_validation=False, huge_tree=False,
        remove_comments=False, remove_pis=True,
    )


def parse_xml(data: bytes) -> etree._Element:
    """Parse untrusted XML; ValueError for anything malformed or carrying a DTD."""

    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("DTDs are not allowed.")

    try:
        root = etree.fromstring(data, parser=_parser())
    except etree.XMLSyntaxError:
        raise ValueError("Malformed XML.") from None

    if root.getroottree().docinfo.internalDTD is not None or root.getroottree().docinfo.doctype:
        raise ValueError("DTDs are not allowed.")

    return root


def _instant(value: Optional[str]) -> Optional[datetime]:
    """A SAML xs:dateTime as naive UTC; ValueError when malformed."""

    if value is None:
        return None

    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def _iso(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat() + "Z"


# ============================================================
# METADATA
# ============================================================

def parse_idp_metadata(xml: str) -> Dict[str, Any]:
    """issuer, idp_sso_url (HTTP-Redirect) and signing certificates from IdP metadata XML."""

    data = xml.encode("utf-8") if isinstance(xml, str) else xml

    if len(data) > MAX_METADATA_BYTES:
        raise ValueError("metadata_xml is too large.")

    try:
        root = parse_xml(data)
    except ValueError:
        raise ValueError("metadata_xml is not valid XML (DTDs are not allowed).") from None

    entity = root if root.tag == _q("md", "EntityDescriptor") else root.find(".//md:EntityDescriptor", NS)
    descriptor = entity.find("md:IDPSSODescriptor", NS) if entity is not None else None

    if descriptor is None or not entity.get("entityID"):
        raise ValueError("metadata_xml has no IdP EntityDescriptor / IDPSSODescriptor.")

    sso_url = next(
        (s.get("Location") for s in descriptor.findall("md:SingleSignOnService", NS) if s.get("Binding") == REDIRECT_BINDING),
        None,
    )
    certificates = [
        "".join(c.text.split())
        for key in descriptor.findall("md:KeyDescriptor", NS) if key.get("use") in (None, "signing")
        for c in key.findall(".//ds:X509Certificate", NS) if c.text
    ]

    if not sso_url:
        raise ValueError("metadata_xml has no HTTP-Redirect SingleSignOnService.")

    if not certificates:
        raise ValueError("metadata_xml has no signing certificate.")

    return {"issuer": entity.get("entityID"), "idp_sso_url": sso_url, "idp_certificates": certificates[: sso.MAX_CERTIFICATES]}


def sp_metadata(config: SsoConfig) -> str:
    """Our SP metadata for this config (entity id, ACS, email NameID, signed assertions wanted)."""

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<md:EntityDescriptor xmlns:md="{NS["md"]}" entityID={quoteattr(sso.sp_entity_id(config.id))}>'
        f'<md:SPSSODescriptor AuthnRequestsSigned="false" WantAssertionsSigned="true" '
        f'protocolSupportEnumeration="{NS["samlp"]}">'
        f"<md:NameIDFormat>{EMAIL_FORMAT}</md:NameIDFormat>"
        f'<md:AssertionConsumerService Binding="{POST_BINDING}" Location={quoteattr(sso.acs_url())} index="0" '
        'isDefault="true"/>'
        "</md:SPSSODescriptor></md:EntityDescriptor>\n"
    )


# ============================================================
# AUTHN REQUEST
# ============================================================

def authn_request(config: SsoConfig, request_id: str, now: datetime) -> str:
    return (
        f'<samlp:AuthnRequest xmlns:samlp="{NS["samlp"]}" xmlns:saml="{NS["saml"]}" '
        f'ID="{request_id}" Version="2.0" IssueInstant="{_iso(now)}" '
        f"Destination={quoteattr(config.idp_sso_url)} ProtocolBinding=\"{POST_BINDING}\" "
        f"AssertionConsumerServiceURL={quoteattr(sso.acs_url())}>"
        f"<saml:Issuer>{escape(sso.sp_entity_id(config.id))}</saml:Issuer>"
        f'<samlp:NameIDPolicy Format="{EMAIL_FORMAT}" AllowCreate="true"/>'
        "</samlp:AuthnRequest>"
    )


def start(db: Session, config: SsoConfig, exchange_challenge: Optional[str]) -> str:
    """The IdP URL (HTTP-Redirect binding) to send the browser to."""

    now = utcnow()
    request_id = "_" + secrets.token_hex(20)
    state = sso.create_state(db, config, {"request_id": request_id, "challenge": exchange_challenge}, now)
    deflater = zlib.compressobj(9, zlib.DEFLATED, -15)
    encoded = deflater.compress(authn_request(config, request_id, now).encode()) + deflater.flush()
    query = urlencode({"SAMLRequest": base64.b64encode(encoded).decode(), "RelayState": state})
    return config.idp_sso_url + ("&" if "?" in config.idp_sso_url else "?") + query


# ============================================================
# RESPONSE VALIDATION
# ============================================================

def _verify_signed(element: etree._Element, certificates: List[str]) -> etree._Element:
    """
    Verify the enveloped signature that is a direct child of element and
    references it; returns the signed element as signxml reconstructed it.
    """

    data = etree.tostring(element)
    config = SignatureConfiguration(
        require_x509=True, location="./", expect_references=1,
        signature_methods=SIGNATURE_METHODS, digest_algorithms=DIGEST_ALGORITHMS,
    )
    last_error: Optional[Exception] = None

    for cert in certificates:
        try:
            result = XMLVerifier().verify(data, x509_cert=cert, expect_config=config, id_attribute="ID")
        except (InvalidSignature, InvalidInput, ValueError) as exc:
            last_error = exc
            continue

        signed = result.signed_xml

        if signed is None or signed.tag != element.tag or signed.get("ID") != element.get("ID"):
            raise ValueError("The signature does not cover the expected element.")

        return signed

    raise InvalidSignature(f"No configured certificate verifies the signature ({type(last_error).__name__}).")


def validate_response(
    config: SsoConfig, saml_response_b64: str, expected_request_id: str, now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    The signed assertion's {email, assertion_id, expires_at}; SsoLoginError
    (with a short reason code) for anything invalid.
    """

    now = now or utcnow()
    skew = timedelta(seconds=sso.clock_skew_seconds())

    if not isinstance(saml_response_b64, str) or len(saml_response_b64) > MAX_RESPONSE_BYTES:
        raise SsoLoginError("invalid_response")

    try:
        root = parse_xml(base64.b64decode(saml_response_b64, validate=False))
    except (ValueError, TypeError):
        raise SsoLoginError("invalid_response") from None

    if root.tag != _q("samlp", "Response"):
        raise SsoLoginError("invalid_response")

    # Exactly one assertion anywhere in the document: nothing to wrap around.
    assertions = root.findall(".//saml:Assertion", NS)

    if len(assertions) != 1 or root.find(".//saml:EncryptedAssertion", NS) is not None:
        raise SsoLoginError("invalid_response")

    certificates = config.idp_certificates or []
    assertion = assertions[0]

    try:
        if root.find("ds:Signature", NS) is not None:
            signed_response = _verify_signed(root, certificates)
            signed_assertions = signed_response.findall("saml:Assertion", NS)

            if len(signed_assertions) != 1:
                raise ValueError("The signed response must contain exactly one assertion.")

            # The assertion may carry its own signature too; it must then be valid as well.
            signed = signed_assertions[0]

            if signed.find("ds:Signature", NS) is not None:
                signed = _verify_signed(signed, certificates)
        elif assertion.getparent() is root and assertion.find("ds:Signature", NS) is not None:
            signed = _verify_signed(assertion, certificates)
        else:
            raise SsoLoginError("unsigned")
    except SsoLoginError:
        raise
    except (InvalidSignature, InvalidInput, ValueError) as exc:
        logger.warning("SAML signature rejected for config %s: %s", config.id, type(exc).__name__)
        raise SsoLoginError("invalid_signature") from None

    # The (unsigned when only the assertion is signed) Response envelope.
    status = root.find("samlp:Status/samlp:StatusCode", NS)

    if status is None or status.get("Value") != SUCCESS:
        raise SsoLoginError("idp_error")

    if root.get("Destination") not in (None, sso.acs_url()):
        raise SsoLoginError("wrong_destination")

    if root.get("InResponseTo") not in (None, expected_request_id):
        raise SsoLoginError("unsolicited")

    try:
        claims = _assertion_claims(config, signed, expected_request_id, now, skew)
    except ValueError:
        raise SsoLoginError("invalid_response") from None

    return claims


def _assertion_claims(
    config: SsoConfig, assertion: etree._Element, expected_request_id: str, now: datetime, skew: timedelta,
) -> Dict[str, Any]:
    issuer = assertion.findtext("saml:Issuer", namespaces=NS)

    if (issuer or "").strip() != config.issuer:
        raise SsoLoginError("wrong_issuer")

    assertion_id = assertion.get("ID")

    if not assertion_id or len(assertion_id) > 256:
        raise SsoLoginError("invalid_response")

    conditions = assertion.find("saml:Conditions", NS)

    if conditions is None:
        raise SsoLoginError("invalid_response")

    not_before = _instant(conditions.get("NotBefore"))
    not_on_or_after = _instant(conditions.get("NotOnOrAfter"))

    if not_before is not None and now + skew < not_before:
        raise SsoLoginError("not_yet_valid")

    if not_on_or_after is None or now - skew >= not_on_or_after:
        raise SsoLoginError("expired")

    audiences = [
        (a.text or "").strip()
        for restriction in conditions.findall("saml:AudienceRestriction", NS)
        for a in restriction.findall("saml:Audience", NS)
    ]

    if sso.sp_entity_id(config.id) not in audiences:
        raise SsoLoginError("wrong_audience")

    subject = assertion.find("saml:Subject", NS)

    if subject is None:
        raise SsoLoginError("invalid_response")

    confirmed_until = None

    for confirmation in subject.findall("saml:SubjectConfirmation", NS):
        data = confirmation.find("saml:SubjectConfirmationData", NS)

        if confirmation.get("Method") != BEARER or data is None:
            continue

        until = _instant(data.get("NotOnOrAfter"))

        if data.get("Recipient") != sso.acs_url():
            continue

        if data.get("InResponseTo") != expected_request_id:
            raise SsoLoginError("unsolicited")

        if until is None or now - skew >= until:
            raise SsoLoginError("expired")

        if data.get("NotBefore") is not None and now + skew < _instant(data.get("NotBefore")):
            raise SsoLoginError("not_yet_valid")

        confirmed_until = until
        break

    if confirmed_until is None:
        raise SsoLoginError("wrong_recipient")

    attribute = (config.attribute_mapping or {}).get("email")

    if attribute:
        email = next(
            (
                (value.text or "").strip()
                for attr in assertion.findall("saml:AttributeStatement/saml:Attribute", NS)
                if attr.get("Name") == attribute or attr.get("FriendlyName") == attribute
                for value in attr.findall("saml:AttributeValue", NS)
            ),
            None,
        )
    else:
        email = (subject.findtext("saml:NameID", namespaces=NS) or "").strip() or None

    return {
        "email": email, "assertion_id": assertion_id,
        "expires_at": min(not_on_or_after, confirmed_until) + skew,
    }


def acs(db: Session, saml_response: Optional[str], relay_state: Optional[str]) -> Tuple[SsoConfig, User, Optional[str]]:
    """(config, user, exchange_challenge) for a valid POST to the ACS; SsoLoginError otherwise."""

    event = sso.consume(db, "STATE", relay_state)

    if event is None:
        # No (or a used / expired) RelayState: unsolicited or replayed.
        raise SsoLoginError("unsolicited")

    config = sso.active_config(db, event.sso_config_id, ("SAML",))

    if config is None or config.company_id != event.company_id:
        raise SsoLoginError("invalid_state")

    data = event.data or {}
    claims = validate_response(config, saml_response, data.get("request_id", ""))

    if not sso.remember_once(db, config, "SAML_ASSERTION", claims["assertion_id"], claims["expires_at"]):
        raise SsoLoginError("replayed")

    user = sso.resolve_user(db, config, claims["email"])
    return config, user, data.get("challenge")
