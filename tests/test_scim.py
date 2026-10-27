"""
SCIM 2.0 (3.1): token management, the SCIM error format, user CRUD with
filter and paging, Entra / Okta style PATCH, deactivation that revokes
sessions at once (refresh AND access tokens), groups mapped to roles (never
OWNER), owner accounts untouchable, and company isolation of tokens.
"""

import pytest

from core import scim
from database.models import ScimToken, User
from database.session import SessionLocal
from tests.conftest import PASSWORD, auth_header, register
from tests.test_sso import sso_env, verify_domain  # noqa: F401 - sso_env: the autouse SSO settings + fake DNS

A_DOMAIN = "alpha.example.com"
B_DOMAIN = "beta.example.com"
SCIM_JSON = "application/scim+json"


@pytest.fixture
def env(client, request):
    txt = request.getfixturevalue("sso_env")  # the fake DNS of the autouse fixture
    owner_a = auth_header(register(client, "Alpha Traders", f"owner@{A_DOMAIN}"))
    owner_b = auth_header(register(client, "Beta Imports", f"owner@{B_DOMAIN}"))
    verify_domain(client, owner_a, txt, A_DOMAIN)
    verify_domain(client, owner_b, txt, B_DOMAIN)
    return {"owner_a": owner_a, "owner_b": owner_b, "a": token(client, owner_a), "b": token(client, owner_b)}


def token(client, owner) -> dict:
    response = client.post("/sso/scim-tokens", headers=owner, json={"name": "Entra provisioning"})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["token"].startswith("scdt_scim_") and body["scim_base_url"].endswith("/scim/v2")
    return {"Authorization": f"Bearer {body['token']}", "id": body["id"]}


def h(tok: dict) -> dict:
    return {"Authorization": tok["Authorization"], "Content-Type": SCIM_JSON}


def new_user(client, tok, email, **extra):
    body = {"schemas": [scim.SCHEMA_USER], "userName": email, "active": True, **extra}
    response = client.post("/scim/v2/Users", headers=h(tok), json=body)
    assert response.status_code == 201, response.text
    assert response.headers["content-type"].startswith(SCIM_JSON)
    return response.json()


def patch_op(*operations):
    return {"schemas": [scim.SCHEMA_PATCH], "Operations": list(operations)}


def assert_scim_error(response, status, scim_type=None):
    assert response.status_code == status, response.text
    body = response.json()
    assert body["schemas"] == [scim.SCHEMA_ERROR] and body["status"] == str(status)
    assert response.headers["content-type"].startswith(SCIM_JSON)

    if scim_type:
        assert body["scimType"] == scim_type


# ============================================================
# AUTHENTICATION
# ============================================================

def test_scim_needs_a_valid_company_token(client, env):
    assert_scim_error(client.get("/scim/v2/Users"), 401)
    assert_scim_error(client.get("/scim/v2/Users", headers={"Authorization": "Bearer nope"}), 401)
    # A user's JWT is not a SCIM token.
    assert_scim_error(client.get("/scim/v2/Users", headers=env["owner_a"]), 401)

    forged = env["a"]["Authorization"][:-4] + "AAAA"
    assert_scim_error(client.get("/scim/v2/Users", headers={"Authorization": forged}), 401)

    revoked = client.delete(f"/sso/scim-tokens/{env['a']['id']}", headers=env["owner_a"])
    assert revoked.status_code == 200 and revoked.json()["status"] == "REVOKED"
    assert_scim_error(client.get("/scim/v2/Users", headers=h(env["a"])), 401)


def test_token_management_is_owner_only_shown_once_and_rotatable(client, env):
    listed = client.get("/sso/scim-tokens", headers=env["owner_a"]).json()
    assert len(listed) == 1 and "token" not in listed[0] and listed[0]["status"] == "ACTIVE"

    with SessionLocal() as db:
        row = db.get(ScimToken, env["a"]["id"])
        assert env["a"]["Authorization"].split()[1] not in (row.hashed_token, row.prefix)

    rotated = client.post(f"/sso/scim-tokens/{env['a']['id']}/rotate", headers=env["owner_a"])
    assert rotated.status_code == 201
    assert_scim_error(client.get("/scim/v2/Users", headers=h(env["a"])), 401)
    assert client.get("/scim/v2/Users", headers={"Authorization": f"Bearer {rotated.json()['token']}"}).status_code == 200

    # B cannot see, revoke or rotate A's tokens.
    assert all(t["id"] != env["a"]["id"] for t in client.get("/sso/scim-tokens", headers=env["owner_b"]).json())
    assert client.delete(f"/sso/scim-tokens/{rotated.json()['id']}", headers=env["owner_b"]).status_code == 404
    assert client.post(f"/sso/scim-tokens/{rotated.json()['id']}/rotate", headers=env["owner_b"]).status_code == 404


def test_discovery_endpoints(client, env):
    spc = client.get("/scim/v2/ServiceProviderConfig", headers=h(env["a"])).json()
    assert spc["patch"]["supported"] is True and spc["filter"]["supported"] is True and spc["bulk"]["supported"] is False
    types = client.get("/scim/v2/ResourceTypes", headers=h(env["a"])).json()
    assert {r["id"] for r in types["Resources"]} == {"User", "Group"}
    schemas = client.get("/scim/v2/Schemas", headers=h(env["a"])).json()
    assert {s["id"] for s in schemas["Resources"]} == {scim.SCHEMA_USER, scim.SCHEMA_GROUP}


# ============================================================
# USERS
# ============================================================

def test_create_get_and_conflicts(client, env):
    user = new_user(client, env["a"], f"Jane@{A_DOMAIN}", externalId="entra-oid-1")
    assert user["userName"] == f"jane@{A_DOMAIN}" and user["active"] is True and user["externalId"] == "entra-oid-1"
    assert user["roles"] == [{"value": "VIEWER", "primary": True}]
    assert user["meta"]["location"].endswith(f"/scim/v2/Users/{user['id']}")
    assert client.get(f"/scim/v2/Users/{user['id']}", headers=h(env["a"])).json()["userName"] == f"jane@{A_DOMAIN}"

    # Duplicate, outside the verified domains, another company's domain, not an email.
    body = {"schemas": [scim.SCHEMA_USER]}
    assert_scim_error(client.post("/scim/v2/Users", headers=h(env["a"]), json={**body, "userName": f"jane@{A_DOMAIN}"}), 409, "uniqueness")
    assert_scim_error(client.post("/scim/v2/Users", headers=h(env["a"]), json={**body, "userName": "x@gmail.com"}), 400, "invalidValue")
    assert_scim_error(client.post("/scim/v2/Users", headers=h(env["a"]), json={**body, "userName": f"x@{B_DOMAIN}"}), 400, "invalidValue")
    assert_scim_error(client.post("/scim/v2/Users", headers=h(env["a"]), json={**body, "userName": "nope"}), 400, "invalidValue")

    # SCIM users sign in through SSO only.
    assert client.post("/auth/login", json={"email": f"jane@{A_DOMAIN}", "password": PASSWORD}).status_code == 401
    assert_scim_error(client.get("/scim/v2/Users/999999", headers=h(env["a"])), 404)
    assert_scim_error(client.get("/scim/v2/Users/not-a-number", headers=h(env["a"])), 404)


def test_filter_and_paging(client, env):
    for n in range(5):
        new_user(client, env["a"], f"user{n}@{A_DOMAIN}", externalId=f"ext-{n}")

    everyone = client.get("/scim/v2/Users", headers=h(env["a"])).json()
    assert everyone["schemas"] == [scim.SCHEMA_LIST] and everyone["totalResults"] == 6  # + the owner

    found = client.get("/scim/v2/Users", headers=h(env["a"]), params={"filter": f'userName eq "USER3@{A_DOMAIN}"'}).json()
    assert found["totalResults"] == 1 and found["Resources"][0]["userName"] == f"user3@{A_DOMAIN}"
    by_external = client.get("/scim/v2/Users", headers=h(env["a"]), params={"filter": 'externalId eq "ext-4"'}).json()
    assert [r["userName"] for r in by_external["Resources"]] == [f"user4@{A_DOMAIN}"]
    none = client.get("/scim/v2/Users", headers=h(env["a"]), params={"filter": 'userName eq "ghost@alpha.example.com"'}).json()
    assert none["totalResults"] == 0 and none["Resources"] == []

    page = client.get("/scim/v2/Users", headers=h(env["a"]), params={"startIndex": 2, "count": 2}).json()
    assert page["startIndex"] == 2 and page["itemsPerPage"] == 2 and page["totalResults"] == 6
    assert [r["userName"] for r in page["Resources"]] == [f"user0@{A_DOMAIN}", f"user1@{A_DOMAIN}"]
    assert client.get("/scim/v2/Users", headers=h(env["a"]), params={"count": 0}).json()["Resources"] == []

    assert_scim_error(client.get("/scim/v2/Users", headers=h(env["a"]), params={"filter": 'userName co "user"'}), 400, "invalidFilter")
    assert_scim_error(client.get("/scim/v2/Users", headers=h(env["a"]), params={"filter": 'password eq "x"'}), 400, "invalidFilter")


def test_put_and_patch(client, env):
    user = new_user(client, env["a"], f"jane@{A_DOMAIN}")
    url = f"/scim/v2/Users/{user['id']}"

    replaced = client.put(url, headers=h(env["a"]), json={
        "schemas": [scim.SCHEMA_USER], "userName": f"jane.doe@{A_DOMAIN}", "active": True, "externalId": "oid-9",
        "name": {"givenName": "Jane"},
    })
    assert replaced.status_code == 200 and replaced.json()["userName"] == f"jane.doe@{A_DOMAIN}"

    # Okta style (no path) and Entra style (capitalised op, string boolean).
    okta = client.patch(url, headers=h(env["a"]), json=patch_op({"op": "replace", "value": {"active": False}}))
    assert okta.status_code == 200 and okta.json()["active"] is False
    entra = client.patch(url, headers=h(env["a"]), json=patch_op(
        {"op": "Replace", "path": "active", "value": "True"},
        {"op": "Replace", "path": 'emails[type eq "work"].value', "value": f"jd@{A_DOMAIN}"},
        {"op": "Add", "path": "name.familyName", "value": "Doe"},
    ))
    assert entra.status_code == 200 and entra.json()["active"] is True and entra.json()["userName"] == f"jd@{A_DOMAIN}"

    assert_scim_error(client.patch(url, headers=h(env["a"]), json=patch_op({"op": "jump", "path": "active"})), 400, "invalidSyntax")
    assert_scim_error(client.patch(url, headers=h(env["a"]), json={"Operations": []}), 400, "invalidSyntax")
    assert_scim_error(client.patch(url, headers=h(env["a"]), json=patch_op({"op": "replace", "path": "active", "value": "maybe"})), 400, "invalidValue")
    assert_scim_error(client.patch(url, headers=h(env["a"]), json=patch_op({"op": "replace", "path": "userName", "value": "x@gmail.com"})), 400)


@pytest.mark.parametrize("how", ["patch", "put", "delete"])
def test_deactivation_revokes_sessions_immediately(client, env, how):
    """The user's refresh token AND the access token they already hold stop working at once."""

    created = client.post("/users", headers=env["owner_a"], json={"email": f"jane@{A_DOMAIN}", "password": PASSWORD, "role": "ADMIN"})
    user_id = created.json()["id"]
    tokens = client.post("/auth/login", json={"email": f"jane@{A_DOMAIN}", "password": PASSWORD}).json()
    assert client.get("/products", headers=auth_header(tokens)).status_code == 200

    url = f"/scim/v2/Users/{user_id}"

    if how == "patch":
        response = client.patch(url, headers=h(env["a"]), json=patch_op({"op": "Replace", "path": "active", "value": "False"}))
    elif how == "put":
        response = client.put(url, headers=h(env["a"]), json={"userName": f"jane@{A_DOMAIN}", "active": False})
    else:
        response = client.delete(url, headers=h(env["a"]))

    assert response.status_code in (200, 204), response.text
    assert client.get("/products", headers=auth_header(tokens)).status_code == 401
    assert client.get("/auth/me", headers=auth_header(tokens)).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401
    assert client.post("/auth/login", json={"email": f"jane@{A_DOMAIN}", "password": PASSWORD}).status_code == 401

    # Deactivated, not deleted: still listed, active false.
    assert client.get(url, headers=h(env["a"])).json()["active"] is False


def test_owner_accounts_are_read_only_through_scim(client, env):
    owner = client.get("/scim/v2/Users", headers=h(env["a"]), params={"filter": f'userName eq "owner@{A_DOMAIN}"'}).json()
    owner_id = owner["Resources"][0]["id"]
    url = f"/scim/v2/Users/{owner_id}"
    assert_scim_error(client.patch(url, headers=h(env["a"]), json=patch_op({"op": "replace", "path": "active", "value": False})), 403, "mutability")
    assert_scim_error(client.delete(url, headers=h(env["a"])), 403, "mutability")
    assert_scim_error(client.put(url, headers=h(env["a"]), json={"userName": f"owner@{A_DOMAIN}", "active": False}), 403)
    assert client.get("/auth/me", headers=env["owner_a"]).json()["is_active"] is True


# ============================================================
# GROUPS AND ROLES
# ============================================================

def role_of(user_id: int) -> str:
    with SessionLocal() as db:
        return db.get(User, int(user_id)).role


def test_groups_map_to_roles_and_never_owner(client, env):
    jane = new_user(client, env["a"], f"jane@{A_DOMAIN}")
    joe = new_user(client, env["a"], f"joe@{A_DOMAIN}")
    group = client.post("/scim/v2/Groups", headers=h(env["a"]), json={
        "schemas": [scim.SCHEMA_GROUP], "displayName": "SCDT Admins", "externalId": "grp-1",
        "members": [{"value": jane["id"]}],
    })
    assert group.status_code == 201, group.text
    group = group.json()
    assert [m["value"] for m in group["members"]] == [jane["id"]]
    assert role_of(jane["id"]) == "VIEWER"  # not mapped yet

    # The owner maps the group: members become ADMIN at once. OWNER can never be mapped.
    listed = client.get("/sso/scim-groups", headers=env["owner_a"]).json()
    assert listed == [{"id": int(group["id"]), "display_name": "SCDT Admins", "external_id": "grp-1", "role": None, "members": 1}]
    assert client.patch(f"/sso/scim-groups/{group['id']}", headers=env["owner_a"], json={"role": "OWNER"}).status_code == 422
    mapped = client.patch(f"/sso/scim-groups/{group['id']}", headers=env["owner_a"], json={"role": "ADMIN"})
    assert mapped.status_code == 200 and mapped.json()["role"] == "ADMIN"
    assert role_of(jane["id"]) == "ADMIN"

    # Entra: add joe, remove jane with a filtered path.
    url = f"/scim/v2/Groups/{group['id']}"
    client.patch(url, headers=h(env["a"]), json=patch_op({"op": "Add", "path": "members", "value": [{"value": joe["id"]}]}))
    assert role_of(joe["id"]) == "ADMIN"
    removed = client.patch(url, headers=h(env["a"]), json=patch_op({"op": "Remove", "path": f'members[value eq "{jane["id"]}"]'}))
    assert [m["value"] for m in removed.json()["members"]] == [joe["id"]]
    assert role_of(jane["id"]) == "VIEWER"
    assert client.get(f"/scim/v2/Users/{joe['id']}", headers=h(env["a"])).json()["groups"][0]["display"] == "SCDT Admins"

    # Okta: replace members; rename.
    client.patch(url, headers=h(env["a"]), json=patch_op(
        {"op": "replace", "value": {"displayName": "Admins", "members": [{"value": jane["id"]}]}},
    ))
    assert role_of(jane["id"]) == "ADMIN" and role_of(joe["id"]) == "VIEWER"

    # The owner in an ADMIN group stays OWNER.
    owner_id = client.get("/auth/me", headers=env["owner_a"]).json()["id"]
    client.put(url, headers=h(env["a"]), json={"displayName": "Admins", "members": [{"value": str(owner_id)}, {"value": jane["id"]}]})
    assert role_of(owner_id) == "OWNER"

    # Filter, then delete: members fall back to VIEWER.
    found = client.get("/scim/v2/Groups", headers=h(env["a"]), params={"filter": 'displayName eq "Admins"'}).json()
    assert found["totalResults"] == 1
    assert client.delete(url, headers=h(env["a"])).status_code == 204
    assert role_of(jane["id"]) == "VIEWER" and role_of(owner_id) == "OWNER"
    assert_scim_error(client.get(url, headers=h(env["a"])), 404)


def test_group_validation(client, env):
    assert_scim_error(client.post("/scim/v2/Groups", headers=h(env["a"]), json={"displayName": ""}), 400)
    client.post("/scim/v2/Groups", headers=h(env["a"]), json={"displayName": "Team"})
    assert_scim_error(client.post("/scim/v2/Groups", headers=h(env["a"]), json={"displayName": "Team"}), 409, "uniqueness")
    assert_scim_error(client.post("/scim/v2/Groups", headers=h(env["a"]), json={"displayName": "X", "members": [{"value": "abc"}]}), 400)


# ============================================================
# ISOLATION
# ============================================================

def test_a_company_token_cannot_see_or_touch_another_company(client, env):
    a_user = new_user(client, env["a"], f"jane@{A_DOMAIN}")
    a_group = client.post("/scim/v2/Groups", headers=h(env["a"]), json={"displayName": "Alpha team"}).json()
    b = h(env["b"])

    listed = client.get("/scim/v2/Users", headers=b).json()
    assert A_DOMAIN not in str(listed) and listed["totalResults"] == 1  # B's owner only
    assert client.get("/scim/v2/Users", headers=b, params={"filter": f'userName eq "jane@{A_DOMAIN}"'}).json()["totalResults"] == 0
    assert "Alpha team" not in client.get("/scim/v2/Groups", headers=b).text

    url = f"/scim/v2/Users/{a_user['id']}"
    assert_scim_error(client.get(url, headers=b), 404)
    assert_scim_error(client.patch(url, headers=b, json=patch_op({"op": "replace", "path": "active", "value": False})), 404)
    assert_scim_error(client.put(url, headers=b, json={"userName": f"jane@{B_DOMAIN}", "active": False}), 404)
    assert_scim_error(client.delete(url, headers=b), 404)
    assert_scim_error(client.get(f"/scim/v2/Groups/{a_group['id']}", headers=b), 404)
    assert_scim_error(client.delete(f"/scim/v2/Groups/{a_group['id']}", headers=b), 404)

    # A's user cannot be put into B's group; B's owner cannot map A's group.
    assert_scim_error(client.post("/scim/v2/Groups", headers=b, json={"displayName": "Steal", "members": [{"value": a_user["id"]}]}), 400)
    assert client.patch(f"/sso/scim-groups/{a_group['id']}", headers=env["owner_b"], json={"role": "ADMIN"}).status_code == 404

    assert client.get(url, headers=h(env["a"])).json()["active"] is True
