"""
SSO (3.1): verified domains, OIDC and SAML sign-in against fake identity
providers whose keys and certificates are generated at test time, the
one-time login code, SSO enforcement with break-glass owners, and the OWNER
administration API. No network: discovery / JWKS / token calls and DNS are
replaced.
"""

import base64
import time
import zlib
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pyotp
import pytest
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from joserfc import jwt as jose_jwt
from joserfc.jwk import RSAKey
from lxml import etree
from signxml import XMLSigner
from signxml.algorithms import CanonicalizationMethod, DigestAlgorithm, SignatureMethod

from core import mfa, sso, sso_oidc
from database.models import SsoEvent, User
from database.session import SessionLocal
from tests.conftest import PASSWORD, auth_header, register

API = "https://api.scdt.test"
APP = "https://app.scdt.test"
OIDC_ISSUER = "https://login.idp.test/tenant-1"
CLIENT_ID = "scdt-client"
CLIENT_SECRET = "oidc-client-secret-value"
SAML_ISSUER = "https://saml.idp.test/entity"
SAML_SSO_URL = "https://saml.idp.test/sso"
DOMAIN = "alpha.example.com"


# ============================================================
# FIXTURES
# ============================================================

@pytest.fixture(autouse=True)
def sso_env(monkeypatch):
    monkeypatch.setenv("SSO_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("SSO_SP_BASE_URL", API)
    monkeypatch.setenv("SSO_DASHBOARD_URL", APP)
    monkeypatch.setenv("SSO_CLOCK_SKEW_SECONDS", "120")
    sso_oidc._cache.clear()
    mfa._failure_storage.reset()
    txt = {}
    monkeypatch.setattr(sso, "_resolve_txt", lambda name: list(txt.get(name, [])))
    yield txt
    sso_oidc._cache.clear()


def verify_domain(client, headers, txt, domain=DOMAIN) -> dict:
    added = client.post("/sso/domains", headers=headers, json={"domain": domain})
    assert added.status_code == 201, added.text
    row = added.json()
    txt[row["txt_record_name"]] = [row["txt_record_value"]]
    verified = client.post(f"/sso/domains/{row['id']}/verify", headers=headers)
    assert verified.status_code == 200 and verified.json()["verified"] is True, verified.text
    return verified.json()


def add_user(client, owner, email, role="VIEWER") -> dict:
    response = client.post("/users", headers=owner, json={"email": email, "password": PASSWORD, "role": role})
    assert response.status_code == 201, response.text
    return response.json()


def query_of(url: str) -> dict:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


# Every sign-in sends the S256 of this verifier (as the web app does); exchange() proves it unless told not to.
VERIFIER = "test-exchange-verifier-0123456789abcdefghijklmnop"


def exchange(client, location, verifier=VERIFIER):
    params = query_of(location)
    assert urlsplit(location).netloc == "app.scdt.test"
    assert "sso_code" in params, location
    body = {"code": params["sso_code"]}

    if verifier:
        body["code_verifier"] = verifier

    return client.post("/auth/sso/exchange", json=body)


def sso_error(response) -> str:
    assert response.status_code in (302, 303), response.text
    return query_of(response.headers["location"]).get("sso_error")


# ============================================================
# FAKE OIDC PROVIDER
# ============================================================

class FakeOidc:
    def __init__(self, monkeypatch):
        self.key = RSAKey.generate_key(2048, parameters={"kid": "idp-1"}, private=True)
        self.claims = {}
        self.sign_with = self.key
        self.token_requests = []
        self.next_id_token = None
        monkeypatch.setattr(sso_oidc, "_get_json", self.get_json)
        monkeypatch.setattr(sso_oidc, "_post_form", self.post_form)

    def get_json(self, url):
        if url == OIDC_ISSUER + "/.well-known/openid-configuration":
            return {
                "issuer": OIDC_ISSUER, "authorization_endpoint": OIDC_ISSUER + "/authorize",
                "token_endpoint": OIDC_ISSUER + "/token", "jwks_uri": OIDC_ISSUER + "/keys",
            }

        if url == OIDC_ISSUER + "/keys":
            return {"keys": [self.key.as_dict(private=False)]}

        raise AssertionError(f"unexpected fetch {url}")

    def id_token(self, sent_nonce, **overrides):
        now = int(time.time())
        claims = {
            "iss": OIDC_ISSUER, "aud": CLIENT_ID, "sub": "idp-user-1", "email": f"jane@{DOMAIN}",
            "email_verified": True, "nonce": sent_nonce, "iat": now, "exp": now + 600,
        }
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jose_jwt.encode({"alg": "RS256", "kid": "idp-1"}, claims, self.sign_with)

    def post_form(self, url, form):
        assert url == OIDC_ISSUER + "/token"
        self.token_requests.append(dict(form))
        return {"access_token": "idp-access", "token_type": "Bearer", "id_token": self.next_id_token}


@pytest.fixture
def oidc(monkeypatch):
    return FakeOidc(monkeypatch)


def oidc_config(client, owner, **extra) -> dict:
    body = {
        "protocol": "OIDC", "name": "Entra", "issuer": OIDC_ISSUER, "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET, **extra,
    }
    response = client.post("/sso/configs", headers=owner, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def oidc_start(client, config_id, **params):
    params.setdefault("exchange_challenge", sso.s256(VERIFIER))
    response = client.get(f"/auth/sso/{config_id}/start", params=params, follow_redirects=False)
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert location.startswith(OIDC_ISSUER + "/authorize?")
    return query_of(location)


def oidc_login(client, oidc, config_id, *, verifier=None, **claims):
    params = {}

    if verifier:
        params["exchange_challenge"] = sso.s256(verifier)

    auth = oidc_start(client, config_id, **params)
    oidc.next_id_token = oidc.id_token(auth["nonce"], **claims)
    return client.get("/auth/sso/oidc/callback", params={"code": "auth-code-1", "state": auth["state"]},
                      follow_redirects=False), auth


# ============================================================
# FAKE SAML IDP
# ============================================================

def _keypair(common_name="idp"):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365)).sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return key_pem, cert.public_bytes(serialization.Encoding.PEM)


SAMLP = "urn:oasis:names:tc:SAML:2.0:protocol"
SAML = "urn:oasis:names:tc:SAML:2.0:assertion"


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeSaml:
    def __init__(self):
        self.key, self.cert = _keypair()
        self.other_key, self.other_cert = _keypair("attacker")
        self.counter = 0

    def assertion_xml(self, request_id, config_id, *, email=f"jane@{DOMAIN}", assertion_id=None, audience=None,
                      not_before=None, not_on_or_after=None, recipient=None, issuer=SAML_ISSUER):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.counter += 1
        assertion_id = assertion_id or f"_assertion{self.counter}{int(time.time() * 1000)}"
        not_before = not_before or now - timedelta(seconds=30)
        not_on_or_after = not_on_or_after or now + timedelta(minutes=5)
        audience = audience or sso.sp_entity_id(config_id)
        recipient = recipient or sso.acs_url()
        return (
            f'<saml:Assertion xmlns:saml="{SAML}" ID="{assertion_id}" Version="2.0" IssueInstant="{_iso(now)}">'
            f"<saml:Issuer>{issuer}</saml:Issuer>"
            '<ds:Signature xmlns:ds="http://www.w3.org/2000/09/xmldsig#" Id="placeholder"/>'
            f'<saml:Subject><saml:NameID Format="urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress">{email}</saml:NameID>'
            '<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">'
            f'<saml:SubjectConfirmationData InResponseTo="{request_id}" Recipient="{recipient}" '
            f'NotOnOrAfter="{_iso(not_on_or_after)}"/></saml:SubjectConfirmation></saml:Subject>'
            f'<saml:Conditions NotBefore="{_iso(not_before)}" NotOnOrAfter="{_iso(not_on_or_after)}">'
            f"<saml:AudienceRestriction><saml:Audience>{audience}</saml:Audience></saml:AudienceRestriction>"
            "</saml:Conditions>"
            f'<saml:AuthnStatement AuthnInstant="{_iso(now)}"><saml:AuthnContext><saml:AuthnContextClassRef>'
            "urn:oasis:names:tc:SAML:2.0:ac:classes:PasswordProtectedTransport</saml:AuthnContextClassRef>"
            "</saml:AuthnContext></saml:AuthnStatement></saml:Assertion>"
        )

    def sign(self, element, key=None, cert=None):
        return XMLSigner(
            signature_algorithm=SignatureMethod.RSA_SHA256, digest_algorithm=DigestAlgorithm.SHA256,
            c14n_algorithm=CanonicalizationMethod.EXCLUSIVE_XML_CANONICALIZATION_1_0,
        ).sign(element, key=key or self.key, cert=cert or self.cert, reference_uri=element.get("ID"), id_attribute="ID")

    def response(self, request_id, config_id, *, sign_assertion=True, sign_response=False, key=None, cert=None,
                 in_response_to=None, destination=None, mutate=None, **assertion_kwargs):
        """Base64 SAMLResponse. mutate(root) runs after signing (tampering / wrapping)."""

        assertion = etree.fromstring(self.assertion_xml(request_id, config_id, **assertion_kwargs))

        if sign_assertion:
            assertion = self.sign(assertion, key, cert)
        else:
            assertion.remove(assertion.find("{http://www.w3.org/2000/09/xmldsig#}Signature"))

        root = etree.fromstring(
            f'<samlp:Response xmlns:samlp="{SAMLP}" xmlns:saml="{SAML}" ID="_resp{self.counter}" Version="2.0" '
            f'IssueInstant="{_iso(datetime.now(timezone.utc))}" Destination="{destination or sso.acs_url()}" '
            f'InResponseTo="{in_response_to or request_id}">'
            f"<saml:Issuer>{SAML_ISSUER}</saml:Issuer>"
            + ('<ds:Signature xmlns:ds="http://www.w3.org/2000/09/xmldsig#" Id="placeholder"/>' if sign_response else "")
            + '<samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>'
            "</samlp:Response>"
        )
        root.append(assertion)

        if sign_response:
            root = self.sign(root, key, cert)

        if mutate:
            root = mutate(root) or root

        return base64.b64encode(etree.tostring(root)).decode()


@pytest.fixture
def saml():
    return FakeSaml()


def saml_config(client, owner, idp, **extra) -> dict:
    body = {
        "protocol": "SAML", "name": "Okta SAML", "issuer": SAML_ISSUER, "idp_sso_url": SAML_SSO_URL,
        "idp_certificates": [idp.cert.decode()], **extra,
    }
    response = client.post("/sso/configs", headers=owner, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def saml_start(client, config_id, **params):
    params.setdefault("exchange_challenge", sso.s256(VERIFIER))
    response = client.get(f"/auth/sso/{config_id}/start", params=params, follow_redirects=False)
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert location.startswith(SAML_SSO_URL + "?")
    query = query_of(location)
    request_xml = zlib.decompress(base64.b64decode(query["SAMLRequest"]), -15)
    request = etree.fromstring(request_xml)
    assert request.get("AssertionConsumerServiceURL") == f"{API}/auth/sso/saml/acs"
    return request.get("ID"), query["RelayState"]


def post_acs(client, saml_response, relay_state):
    form = {"SAMLResponse": saml_response}

    if relay_state is not None:
        form["RelayState"] = relay_state

    return client.post("/auth/sso/saml/acs", data=form, follow_redirects=False)


@pytest.fixture
def owner_a(client, sso_env):
    owner = auth_header(register(client, "Alpha Traders", f"owner@{DOMAIN}"))
    verify_domain(client, owner, sso_env)
    return owner


# ============================================================
# DOMAINS
# ============================================================

def test_domain_verification_with_txt_record(client, sso_env):
    owner = auth_header(register(client, "Alpha Traders", f"owner@{DOMAIN}"))
    row = client.post("/sso/domains", headers=owner, json={"domain": "Alpha.Example.com."}).json()
    assert row["domain"] == DOMAIN and row["verified"] is False
    assert row["txt_record_name"] == f"_scdt-verification.{DOMAIN}"
    assert row["txt_record_value"].startswith("scdt-verification=")

    # Not published yet, then a wrong value: refused with instructions, still unverified.
    missing = client.post(f"/sso/domains/{row['id']}/verify", headers=owner)
    assert missing.status_code == 422 and row["txt_record_name"] in missing.json()["detail"]
    sso_env[row["txt_record_name"]] = ["scdt-verification=wrong", "v=spf1 -all"]
    assert client.post(f"/sso/domains/{row['id']}/verify", headers=owner).status_code == 422

    sso_env[row["txt_record_name"]] = ["v=spf1 -all", row["txt_record_value"]]
    verified = client.post(f"/sso/domains/{row['id']}/verify", headers=owner).json()
    assert verified["verified"] is True and verified["verified_at"]
    assert client.get("/sso/domains", headers=owner).json()[0]["verified"] is True


@pytest.mark.parametrize("domain", ["gmail.com", "Outlook.com", "yahoo.co.uk"])
def test_public_email_domains_are_refused(client, domain):
    owner = auth_header(register(client, "Alpha Traders", f"owner@{DOMAIN}"))
    response = client.post("/sso/domains", headers=owner, json={"domain": domain})
    assert response.status_code == 422 and "Public email domains" in response.json()["detail"]


@pytest.mark.parametrize("domain", ["localhost", "not a domain", "-bad.example.com", "10.0.0.1", "a" * 70 + ".com"])
def test_invalid_domains_are_refused(client, domain):
    owner = auth_header(register(client, "Alpha Traders", f"owner@{DOMAIN}"))
    assert client.post("/sso/domains", headers=owner, json={"domain": domain}).status_code == 422


def test_domain_verified_by_one_company_only(client, sso_env):
    a = auth_header(register(client, "Alpha Traders", f"owner@{DOMAIN}"))
    b = auth_header(register(client, "Beta Imports", "owner@beta.example.com"))

    # B claims the domain first (unverified), then A verifies it: B can no longer verify, nor add it anew.
    b_row = client.post("/sso/domains", headers=b, json={"domain": DOMAIN}).json()
    verify_domain(client, a, sso_env)
    sso_env[b_row["txt_record_name"]] = [b_row["txt_record_value"]]
    assert client.post(f"/sso/domains/{b_row['id']}/verify", headers=b).status_code == 409
    client.delete(f"/sso/domains/{b_row['id']}", headers=b)
    taken = client.post("/sso/domains", headers=b, json={"domain": DOMAIN})
    assert taken.status_code == 409 and taken.json()["detail"] == sso.DOMAIN_TAKEN

    # A's domains are A's: B cannot see, verify or delete them.
    a_id = client.get("/sso/domains", headers=a).json()[0]["id"]
    assert client.get("/sso/domains", headers=b).json() == []
    assert client.post(f"/sso/domains/{a_id}/verify", headers=b).status_code == 404
    assert client.delete(f"/sso/domains/{a_id}", headers=b).status_code == 404


def test_discover_depends_only_on_verified_domain(client, owner_a, oidc):
    config = oidc_config(client, owner_a)

    for email in (f"jane@{DOMAIN}", f"nobody-at-all@{DOMAIN}", f"JANE@{DOMAIN.upper()}"):
        found = client.post("/auth/sso/discover", json={"email": email}).json()
        assert found == {"sso": True, "start_url": f"{API}/auth/sso/{config['id']}/start"}

    for email in ("jane@unverified.example.com", "jane@gmail.com", "not-an-email"):
        assert client.post("/auth/sso/discover", json={"email": email}).json() == {"sso": False, "start_url": None}

    client.patch(f"/sso/configs/{config['id']}", headers=owner_a, json={"is_active": False})
    assert client.post("/auth/sso/discover", json={"email": f"jane@{DOMAIN}"}).json()["sso"] is False


# ============================================================
# CONFIGURATION API
# ============================================================

def test_config_secrets_are_encrypted_and_never_returned(client, owner_a, oidc):
    config = oidc_config(client, owner_a)
    assert config["client_secret_set"] is True and "client_secret" not in config
    assert config["redirect_uri"] == f"{API}/auth/sso/oidc/callback"
    assert CLIENT_SECRET not in client.get("/sso/configs", headers=owner_a).text

    with SessionLocal() as db:
        from database.models import SsoConfig

        row = db.get(SsoConfig, config["id"])
        assert CLIENT_SECRET not in row.client_secret_encrypted
        assert sso.client_secret(row) == CLIENT_SECRET

        # Copied to another config, the token does not decrypt.
        other = SsoConfig(**{c.name: getattr(row, c.name) for c in SsoConfig.__table__.columns if c.name not in ("id", "name")},
                          name="copy")
        db.add(other)
        db.commit()

        with pytest.raises(sso.SecretUnreadable):
            sso.client_secret(other)


def test_config_validation(client, owner_a, saml):
    bad = [
        {"protocol": "OIDC", "name": "x", "issuer": "http://insecure.idp.test", "client_id": "c"},
        {"protocol": "OIDC", "name": "x", "issuer": OIDC_ISSUER},
        {"protocol": "SAML", "name": "x", "issuer": SAML_ISSUER, "idp_sso_url": SAML_SSO_URL},
        {"protocol": "SAML", "name": "x", "issuer": SAML_ISSUER, "idp_sso_url": SAML_SSO_URL, "idp_certificates": ["junk"]},
        {"protocol": "OIDC", "name": "x", "issuer": OIDC_ISSUER, "client_id": "c", "default_role": "OWNER"},
    ]

    for body in bad:
        assert client.post("/sso/configs", headers=owner_a, json=body).status_code == 422, body


def test_saml_config_from_idp_metadata_and_sp_metadata(client, owner_a, saml):
    cert_b64 = "".join(saml.cert.decode().splitlines()[1:-1])
    metadata = (
        f'<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata" entityID="{SAML_ISSUER}">'
        '<md:IDPSSODescriptor protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">'
        '<md:KeyDescriptor use="signing"><ds:KeyInfo xmlns:ds="http://www.w3.org/2000/09/xmldsig#"><ds:X509Data>'
        f"<ds:X509Certificate>{cert_b64}</ds:X509Certificate></ds:X509Data></ds:KeyInfo></md:KeyDescriptor>"
        '<md:SingleSignOnService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect" '
        f'Location="{SAML_SSO_URL}"/></md:IDPSSODescriptor></md:EntityDescriptor>'
    )
    config = client.post("/sso/configs", headers=owner_a, json={"protocol": "SAML", "name": "Meta", "metadata_xml": metadata})
    assert config.status_code == 201, config.text
    config = config.json()
    assert config["issuer"] == SAML_ISSUER and config["idp_sso_url"] == SAML_SSO_URL
    assert len(config["idp_certificate_fingerprints"]) == 1
    assert config["acs_url"] == f"{API}/auth/sso/saml/acs"

    sp = client.get(f"/auth/sso/saml/{config['id']}/metadata")
    assert sp.status_code == 200 and sp.headers["content-type"].startswith("application/samlmetadata+xml")
    root = etree.fromstring(sp.content)
    assert root.get("entityID") == config["sp_entity_id"] == f"{API}/auth/sso/saml/{config['id']}/metadata"
    assert f'Location="{API}/auth/sso/saml/acs"' in sp.text

    # XXE in metadata is refused.
    evil = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>' + metadata
    assert client.post("/sso/configs", headers=owner_a, json={"protocol": "SAML", "name": "Evil", "metadata_xml": evil}).status_code == 422


def test_configs_are_owner_only_and_isolated(client, owner_a, oidc):
    config = oidc_config(client, owner_a)
    admin = add_user(client, owner_a, f"admin@{DOMAIN}", "ADMIN")
    admin_headers = auth_header(client.post("/auth/login", json={"email": admin["email"], "password": PASSWORD}).json())
    assert client.get("/sso/configs", headers=admin_headers).status_code == 403

    b = auth_header(register(client, "Beta Imports", "owner@beta.example.com"))
    assert client.get("/sso/configs", headers=b).json() == []
    assert client.get(f"/sso/configs/{config['id']}", headers=b).status_code == 404
    assert client.patch(f"/sso/configs/{config['id']}", headers=b, json={"name": "x"}).status_code == 404
    assert client.delete(f"/sso/configs/{config['id']}", headers=b).status_code == 404
    assert client.get(f"/sso/configs/{config['id']}", headers=owner_a).json()["name"] == "Entra"


def test_secrets_need_the_encryption_key(client, owner_a, monkeypatch):
    monkeypatch.delenv("SSO_ENCRYPTION_KEY")
    response = client.post("/sso/configs", headers=owner_a, json={
        "protocol": "OIDC", "name": "Entra", "issuer": OIDC_ISSUER, "client_id": CLIENT_ID, "client_secret": "s",
    })
    assert response.status_code == 503


# ============================================================
# OIDC
# ============================================================

def test_oidc_sign_in_issues_normal_tokens(client, owner_a, oidc):
    jane = add_user(client, owner_a, f"jane@{DOMAIN}", "ADMIN")
    config = oidc_config(client, owner_a)
    response, auth = oidc_login(client, oidc, config["id"])
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith(f"{APP}/?sso_code=") and "token" not in location.lower().replace("sso_code", "")

    # PKCE: the token request carried the verifier of the challenge sent to the IdP, and the client secret.
    sent = oidc.token_requests[0]
    assert sso.s256(sent["code_verifier"]) == auth["code_challenge"] and auth["code_challenge_method"] == "S256"
    assert sent["client_secret"] == CLIENT_SECRET and sent["redirect_uri"] == f"{API}/auth/sso/oidc/callback"
    assert auth["scope"] == "openid email profile" and auth["client_id"] == CLIENT_ID

    tokens = exchange(client, location)
    assert tokens.status_code == 200, tokens.text
    body = tokens.json()
    assert body["user"]["id"] == jane["id"] and body["user"]["role"] == "ADMIN" and body["refresh_token"]
    assert client.get("/auth/me", headers=auth_header(body)).json()["email"] == f"jane@{DOMAIN}"
    assert client.post("/auth/refresh", json={"refresh_token": body["refresh_token"]}).status_code == 200

    # The login code works once.
    assert exchange(client, location).status_code == 401


@pytest.mark.parametrize(
    "claims, reason",
    [
        ({"aud": "someone-else"}, "invalid_token"),
        ({"iss": "https://evil.idp.test"}, "invalid_token"),
        # Times are offsets from "now" when the test runs (see below), not
        # from collection time: a long suite would otherwise age them.
        ({"exp": -600, "iat": -1200}, "invalid_token"),
        ({"iat": 3600, "exp": 7200}, "invalid_token"),
        ({"nonce": "not-the-nonce"}, "invalid_token"),
        ({"nonce": None}, "invalid_token"),
        ({"aud": [CLIENT_ID, "other"], "azp": "other"}, "invalid_token"),
        ({"email_verified": False}, "email_not_verified"),
        ({"email": "jane@unverified.example.com"}, "domain_not_verified"),
    ],
)
def test_oidc_id_token_checks(client, owner_a, oidc, claims, reason):
    add_user(client, owner_a, f"jane@{DOMAIN}")
    config = oidc_config(client, owner_a)
    now = int(time.time())
    claims = {k: now + v if k in ("exp", "iat") else v for k, v in claims.items()}
    response, _ = oidc_login(client, oidc, config["id"], **claims)
    assert sso_error(response) == reason


def test_oidc_expiry_within_clock_skew_is_accepted(client, owner_a, oidc):
    add_user(client, owner_a, f"jane@{DOMAIN}")
    config = oidc_config(client, owner_a)
    response, _ = oidc_login(client, oidc, config["id"], exp=int(time.time()) - 30)
    assert exchange(client, response.headers["location"]).status_code == 200


def test_oidc_bad_signature_and_none_algorithm(client, owner_a, oidc):
    add_user(client, owner_a, f"jane@{DOMAIN}")
    config = oidc_config(client, owner_a)

    # Signed by another key that claims the IdP's key id.
    oidc.sign_with = RSAKey.generate_key(2048, parameters={"kid": "idp-1"}, private=True)
    response, _ = oidc_login(client, oidc, config["id"])
    assert sso_error(response) == "invalid_token"

    # An unsigned token ("alg": "none").
    auth = oidc_start(client, config["id"])
    header = base64.urlsafe_b64encode(b'{"alg":"none","kid":"idp-1"}').rstrip(b"=").decode()
    now = int(time.time())
    payload = base64.urlsafe_b64encode(
        f'{{"iss":"{OIDC_ISSUER}","aud":"{CLIENT_ID}","sub":"x","email":"jane@{DOMAIN}","nonce":"{auth["nonce"]}",'
        f'"iat":{now},"exp":{now + 600}}}'.encode()
    ).rstrip(b"=").decode()
    oidc.next_id_token = f"{header}.{payload}."
    response = client.get("/auth/sso/oidc/callback", params={"code": "c", "state": auth["state"]}, follow_redirects=False)
    assert sso_error(response) == "invalid_token"


def test_oidc_state_must_match_and_is_single_use(client, owner_a, oidc):
    add_user(client, owner_a, f"jane@{DOMAIN}")
    config = oidc_config(client, owner_a)
    auth = oidc_start(client, config["id"])
    oidc.next_id_token = oidc.id_token(auth["nonce"])

    assert sso_error(client.get("/auth/sso/oidc/callback", params={"code": "c", "state": "x" * 43},
                                follow_redirects=False)) == "invalid_state"
    assert sso_error(client.get("/auth/sso/oidc/callback", params={"code": "c"}, follow_redirects=False)) == "invalid_state"

    ok = client.get("/auth/sso/oidc/callback", params={"code": "c", "state": auth["state"]}, follow_redirects=False)
    assert "sso_code" in query_of(ok.headers["location"])
    again = client.get("/auth/sso/oidc/callback", params={"code": "c", "state": auth["state"]}, follow_redirects=False)
    assert sso_error(again) == "invalid_state"

    # An IdP error uses up the state as well.
    auth = oidc_start(client, config["id"])
    assert sso_error(client.get("/auth/sso/oidc/callback", params={"error": "access_denied", "state": auth["state"]},
                                follow_redirects=False)) == "idp_error"
    assert sso_error(client.get("/auth/sso/oidc/callback", params={"code": "c", "state": auth["state"]},
                                follow_redirects=False)) == "invalid_state"


def test_oidc_nonce_replay_is_refused(client, owner_a, oidc):
    """The same id_token presented in a second sign-in (whose state was given the same nonce) is refused."""

    add_user(client, owner_a, f"jane@{DOMAIN}")
    config = oidc_config(client, owner_a)
    first, auth = oidc_login(client, oidc, config["id"])
    assert "sso_code" in query_of(first.headers["location"])
    replayed_token = oidc.next_id_token

    second = oidc_start(client, config["id"])

    with SessionLocal() as db:
        row = db.query(SsoEvent).filter(SsoEvent.kind == "STATE", SsoEvent.key == sso.digest(second["state"])).one()
        row.data = {**row.data, "nonce": auth["nonce"]}
        db.commit()

    oidc.next_id_token = replayed_token
    response = client.get("/auth/sso/oidc/callback", params={"code": "c", "state": second["state"]}, follow_redirects=False)
    assert sso_error(response) == "replayed"


def test_oidc_exchange_challenge_binds_the_code(client, owner_a, oidc):
    add_user(client, owner_a, f"jane@{DOMAIN}")
    config = oidc_config(client, owner_a)
    verifier = "v" * 50
    response, _ = oidc_login(client, oidc, config["id"], verifier=verifier)
    location = response.headers["location"]
    assert exchange(client, location, verifier=None).status_code == 401  # no verifier: refused, and the code is used up
    response, _ = oidc_login(client, oidc, config["id"], verifier=verifier)
    assert exchange(client, response.headers["location"], verifier="w" * 50).status_code == 401
    response, _ = oidc_login(client, oidc, config["id"], verifier=verifier)
    assert exchange(client, response.headers["location"], verifier=verifier).status_code == 200

    bad = client.get(f"/auth/sso/{config['id']}/start", params={"exchange_challenge": "short"}, follow_redirects=False)
    assert bad.status_code == 422


def test_sign_in_without_exchange_challenge_is_refused(client, owner_a, oidc, saml):
    """Login CSRF: a code from a sign-in nobody bound to a browser could be planted on a victim, so a challenge is required."""

    add_user(client, owner_a, f"jane@{DOMAIN}")
    oidc_cfg = oidc_config(client, owner_a)
    saml_cfg = saml_config(client, owner_a, saml)

    for config in (oidc_cfg, saml_cfg):
        response = client.get(f"/auth/sso/{config['id']}/start", follow_redirects=False)
        assert response.status_code == 422 and "exchange_challenge is required" in response.text

    # A code stored without a challenge (issued before 3.12) is refused even with a verifier.
    with SessionLocal() as db:
        jane = db.query(User).filter(User.email == f"jane@{DOMAIN}").one()
        code = sso.create_login_code(db, db.get(sso.SsoConfig, oidc_cfg["id"]), jane, None)
    assert client.post("/auth/sso/exchange", json={"code": code, "code_verifier": VERIFIER}).status_code == 401


def test_sso_never_links_to_another_company(client, owner_a, oidc):
    """jane@alpha... belongs to Beta (registered before Alpha verified the domain): Alpha's IdP cannot sign her in."""

    b = auth_header(register(client, "Beta Imports", "owner@beta.example.com"))
    add_user(client, b, f"intruder@{DOMAIN}")
    config = oidc_config(client, owner_a, jit_provisioning=True)
    response, _ = oidc_login(client, oidc, config["id"], email=f"intruder@{DOMAIN}")
    assert sso_error(response) == "user_not_allowed"

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == f"intruder@{DOMAIN}").one()
        assert user.company_id != client.get("/auth/me", headers=owner_a).json()["company_id"]


def test_jit_provisioning_is_off_by_default_and_never_owner(client, owner_a, oidc):
    config = oidc_config(client, owner_a)
    response, _ = oidc_login(client, oidc, config["id"], email=f"new@{DOMAIN}")
    assert sso_error(response) == "user_not_provisioned"

    client.patch(f"/sso/configs/{config['id']}", headers=owner_a, json={"jit_provisioning": True, "default_role": "ADMIN"})
    response, _ = oidc_login(client, oidc, config["id"], email=f"new@{DOMAIN}")
    user = exchange(client, response.headers["location"]).json()["user"]
    assert user["email"] == f"new@{DOMAIN}" and user["role"] == "ADMIN"

    # An SSO-only account has no password.
    assert client.post("/auth/login", json={"email": f"new@{DOMAIN}", "password": "!sso-only"}).status_code == 401


def test_inactive_user_cannot_sign_in_with_sso(client, owner_a, oidc):
    jane = add_user(client, owner_a, f"jane@{DOMAIN}")
    client.patch(f"/users/{jane['id']}", headers=owner_a, json={"is_active": False})
    config = oidc_config(client, owner_a)
    response, _ = oidc_login(client, oidc, config["id"])
    assert sso_error(response) == "user_inactive"


def test_start_with_unknown_or_inactive_config(client, owner_a, oidc):
    assert sso_error(client.get("/auth/sso/999/start", follow_redirects=False)) == "sso_not_available"
    config = oidc_config(client, owner_a, is_active=False)
    assert sso_error(client.get(f"/auth/sso/{config['id']}/start", follow_redirects=False)) == "sso_not_available"


# ============================================================
# SAML
# ============================================================

def saml_ok(client, response):
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert "sso_code" in query_of(location), location
    return exchange(client, location)


def test_saml_sign_in_with_signed_assertion(client, owner_a, saml):
    jane = add_user(client, owner_a, f"jane@{DOMAIN}")
    config = saml_config(client, owner_a, saml)
    request_id, relay = saml_start(client, config["id"])
    tokens = saml_ok(client, post_acs(client, saml.response(request_id, config["id"]), relay))
    assert tokens.status_code == 200 and tokens.json()["user"]["id"] == jane["id"]


def test_saml_sign_in_with_signed_response(client, owner_a, saml):
    add_user(client, owner_a, f"jane@{DOMAIN}")
    config = saml_config(client, owner_a, saml)
    request_id, relay = saml_start(client, config["id"])
    response = saml.response(request_id, config["id"], sign_assertion=False, sign_response=True)
    assert saml_ok(client, post_acs(client, response, relay)).status_code == 200


def test_saml_email_from_attribute_mapping(client, owner_a, saml):
    add_user(client, owner_a, f"jane@{DOMAIN}")
    config = saml_config(client, owner_a, saml, attribute_mapping={"email": "mail"})
    request_id, relay = saml_start(client, config["id"])

    def add_attribute(xml):
        return xml.replace(
            "</saml:Assertion>",
            '<saml:AttributeStatement><saml:Attribute Name="mail"><saml:AttributeValue>'
            f"jane@{DOMAIN}</saml:AttributeValue></saml:Attribute></saml:AttributeStatement></saml:Assertion>",
        )

    original = saml.assertion_xml
    saml.assertion_xml = lambda *a, **k: add_attribute(original(*a, **{**k, "email": "ignored-nameid@x.test"}))
    assert saml_ok(client, post_acs(client, saml.response(request_id, config["id"]), relay)).status_code == 200


def _tamper_email(root):
    name_id = root.find(f".//{{{SAML}}}NameID")
    name_id.text = f"owner@{DOMAIN}"


def _wrap(saml_idp, request_id, config_id):
    """Signature wrapping: keep the IdP-signed assertion (for jane) and inject an unsigned one (for the owner)."""

    def mutate(root):
        evil = etree.fromstring(saml_idp.assertion_xml(request_id, config_id, email=f"owner@{DOMAIN}", assertion_id="_evil"))
        evil.remove(evil.find("{http://www.w3.org/2000/09/xmldsig#}Signature"))
        root.insert(2, evil)

    return mutate


def _wrap_inside(saml_idp, request_id, config_id):
    """Variant: the signed assertion hidden inside the injected one's Extensions-like child."""

    def mutate(root):
        signed = root.find(f"{{{SAML}}}Assertion")
        evil = etree.fromstring(saml_idp.assertion_xml(request_id, config_id, email=f"owner@{DOMAIN}", assertion_id="_evil"))
        evil.remove(evil.find("{http://www.w3.org/2000/09/xmldsig#}Signature"))
        root.remove(signed)
        evil.append(signed)
        root.append(evil)

    return mutate


@pytest.mark.parametrize(
    "case, reason",
    [
        ("tampered", "invalid_signature"),
        ("wrong_key", "invalid_signature"),
        ("unsigned", "unsigned"),
        ("wrapped", "invalid_response"),
        ("wrapped_inside", "invalid_response"),
        ("wrong_audience", "wrong_audience"),
        ("wrong_issuer", "wrong_issuer"),
        ("expired", "expired"),
        ("not_yet_valid", "not_yet_valid"),
        ("wrong_recipient", "wrong_recipient"),
        ("wrong_destination", "wrong_destination"),
        ("in_response_to_mismatch", "unsolicited"),
        ("other_domain", "domain_not_verified"),
    ],
)
def test_saml_response_checks(client, owner_a, saml, case, reason):
    add_user(client, owner_a, f"jane@{DOMAIN}")
    config = saml_config(client, owner_a, saml)
    request_id, relay = saml_start(client, config["id"])
    cid = config["id"]
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    build = {
        "tampered": lambda: saml.response(request_id, cid, mutate=_tamper_email),
        "wrong_key": lambda: saml.response(request_id, cid, key=saml.other_key, cert=saml.other_cert),
        "unsigned": lambda: saml.response(request_id, cid, sign_assertion=False),
        "wrapped": lambda: saml.response(request_id, cid, mutate=_wrap(saml, request_id, cid)),
        "wrapped_inside": lambda: saml.response(request_id, cid, mutate=_wrap_inside(saml, request_id, cid)),
        "wrong_audience": lambda: saml.response(request_id, cid, audience="https://other-sp.test"),
        "wrong_issuer": lambda: saml.response(request_id, cid, issuer="https://evil.idp.test"),
        "expired": lambda: saml.response(request_id, cid, not_before=now - timedelta(minutes=20),
                                         not_on_or_after=now - timedelta(minutes=10)),
        "not_yet_valid": lambda: saml.response(request_id, cid, not_before=now + timedelta(minutes=10)),
        "wrong_recipient": lambda: saml.response(request_id, cid, recipient="https://other-sp.test/acs"),
        "wrong_destination": lambda: saml.response(request_id, cid, destination="https://other-sp.test/acs"),
        "in_response_to_mismatch": lambda: saml.response("_someone_elses_request", cid),
        "other_domain": lambda: saml.response(request_id, cid, email="jane@unverified.example.com"),
    }[case]
    assert sso_error(post_acs(client, build(), relay)) == reason

    # Nobody was signed in: no login code was issued.
    with SessionLocal() as db:
        assert db.query(SsoEvent).filter(SsoEvent.kind == "LOGIN_CODE").count() == 0


def test_saml_clock_skew(client, owner_a, saml):
    add_user(client, owner_a, f"jane@{DOMAIN}")
    config = saml_config(client, owner_a, saml)
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    # NotBefore 60 s ahead (IdP clock fast) is within the 120 s skew; just-expired 60 s ago too.
    request_id, relay = saml_start(client, config["id"])
    assert saml_ok(client, post_acs(client, saml.response(request_id, config["id"], not_before=now + timedelta(seconds=60)), relay)).status_code == 200
    request_id, relay = saml_start(client, config["id"])
    late = saml.response(request_id, config["id"], not_before=now - timedelta(minutes=5), not_on_or_after=now - timedelta(seconds=60))
    assert saml_ok(client, post_acs(client, late, relay)).status_code == 200


def test_saml_replayed_assertion_is_refused(client, owner_a, saml):
    add_user(client, owner_a, f"jane@{DOMAIN}")
    config = saml_config(client, owner_a, saml)
    request_id, relay = saml_start(client, config["id"])
    response = saml.response(request_id, config["id"], assertion_id="_same_assertion")
    assert saml_ok(client, post_acs(client, response, relay)).status_code == 200

    # The very same POST again: the RelayState is used up.
    assert sso_error(post_acs(client, response, relay)) == "unsolicited"

    # The same assertion id in a new, otherwise valid flow: remembered until it expires.
    request_id, relay = saml_start(client, config["id"])
    assert sso_error(post_acs(client, saml.response(request_id, config["id"], assertion_id="_same_assertion"), relay)) == "replayed"


def test_saml_unsolicited_response_is_refused(client, owner_a, saml):
    add_user(client, owner_a, f"jane@{DOMAIN}")
    config = saml_config(client, owner_a, saml)
    request_id, _ = saml_start(client, config["id"])
    response = saml.response(request_id, config["id"])
    assert sso_error(post_acs(client, response, None)) == "unsolicited"
    assert sso_error(post_acs(client, response, "x" * 43)) == "unsolicited"


def test_saml_xxe_and_garbage_are_refused(client, owner_a, saml):
    config = saml_config(client, owner_a, saml)

    for payload in (
        b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><samlp:Response '
        b'xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol">&x;</samlp:Response>',
        b"not xml at all",
        b"<a/>",
    ):
        _, relay = saml_start(client, config["id"])
        assert sso_error(post_acs(client, base64.b64encode(payload).decode(), relay)) == "invalid_response"

    _, relay = saml_start(client, config["id"])
    assert post_acs(client, "A" * (700 * 1024), relay).status_code == 413


# ============================================================
# ENFORCEMENT AND BREAK-GLASS
# ============================================================

def enable_mfa(client, headers) -> pyotp.TOTP:
    secret = client.post("/auth/mfa/enroll", headers=headers, json={"password": PASSWORD}).json()["secret"]
    totp = pyotp.TOTP(secret)
    response = client.post("/auth/mfa/activate", headers=headers, json={"code": totp.now()})
    assert response.status_code == 200, response.text
    return totp


def test_enforce_sso_blocks_password_login_except_break_glass_owner(client, owner_a, oidc):
    owner_id = client.get("/auth/me", headers=owner_a).json()["id"]
    add_user(client, owner_a, f"jane@{DOMAIN}", "ADMIN")

    # Not without an active config, nor without a break-glass owner with MFA.
    assert client.put("/sso/enforcement", headers=owner_a, json={"enforce": True}).status_code == 409
    config = oidc_config(client, owner_a)
    assert client.put("/sso/enforcement", headers=owner_a, json={"enforce": True}).status_code == 409
    assert client.put(f"/sso/break-glass/{owner_id}", headers=owner_a, json={"enabled": True}).status_code == 422  # no MFA yet

    totp = enable_mfa(client, owner_a)  # (revokes the owner's other sessions; the access token still works)
    glass = client.put(f"/sso/break-glass/{owner_id}", headers=owner_a, json={"enabled": True})
    assert glass.status_code == 200 and glass.json() == {"user_id": owner_id, "sso_break_glass": True, "mfa_enabled": True}
    jane_id = client.get("/users", headers=owner_a).json()[1]["id"]
    assert client.put(f"/sso/break-glass/{jane_id}", headers=owner_a, json={"enabled": True}).status_code == 422  # not an owner

    jane_session = client.post("/auth/login", json={"email": f"jane@{DOMAIN}", "password": PASSWORD}).json()
    enforced = client.put("/sso/enforcement", headers=owner_a, json={"enforce": True})
    assert enforced.status_code == 200 and enforced.json() == {"enforced": True, "active_configs": 1, "break_glass_owner_ids": [owner_id]}

    # Password sessions opened before enforcement end (the break-glass owner keeps hers).
    assert client.post("/auth/refresh", json={"refresh_token": jane_session["refresh_token"]}).status_code == 401

    # Jane must use SSO (said only after a correct password)...
    assert client.post("/auth/login", json={"email": f"jane@{DOMAIN}", "password": PASSWORD}).status_code == 403
    assert client.post("/auth/login", json={"email": f"jane@{DOMAIN}", "password": "Wrong-password-1"}).status_code == 401
    response, _ = oidc_login(client, oidc, config["id"])
    assert exchange(client, response.headers["location"]).status_code == 200

    # ...the break-glass owner signs in with password + TOTP.
    challenge = client.post("/auth/login", json={"email": f"owner@{DOMAIN}", "password": PASSWORD}).json()
    assert challenge["mfa_required"] is True and "access_token" not in challenge
    code = totp.at(time.time() + 30)
    verified = client.post("/auth/mfa/verify", json={"mfa_token": challenge["mfa_token"], "code": code})
    assert verified.status_code == 200 and verified.json()["user"]["sso_break_glass"] is True

    # The last break-glass owner cannot step down, drop MFA, or be demoted / deactivated by another owner.
    assert client.put(f"/sso/break-glass/{owner_id}", headers=owner_a, json={"enabled": False}).status_code == 409
    codes_left = client.post("/auth/mfa/recovery-codes", headers=owner_a, json={"password": PASSWORD, "code": code})
    assert codes_left.status_code == 400  # (that code was just used: replay refused)
    add_user(client, owner_a, f"owner2@{DOMAIN}", "OWNER")  # so the "last owner" rule is not what stops it
    assert client.patch(f"/users/{owner_id}", headers=owner_a, json={"role": "ADMIN"}).status_code == 409

    # Switching enforcement off restores password sign-in.
    assert client.put("/sso/enforcement", headers=owner_a, json={"enforce": False}).json()["enforced"] is False
    assert client.post("/auth/login", json={"email": f"jane@{DOMAIN}", "password": PASSWORD}).status_code == 200


def test_enforcement_api_is_owner_only_and_per_company(client, owner_a, oidc):
    oidc_config(client, owner_a)
    b = auth_header(register(client, "Beta Imports", "owner@beta.example.com"))
    assert client.get("/sso/enforcement", headers=b).json() == {"enforced": False, "active_configs": 0, "break_glass_owner_ids": []}
    a_owner = client.get("/auth/me", headers=owner_a).json()["id"]
    assert client.put(f"/sso/break-glass/{a_owner}", headers=b, json={"enabled": True}).status_code == 404
