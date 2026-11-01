from tests.conftest import PASSWORD, auth_header, register


def test_register_returns_tokens_and_owner(client):
    tokens = register(client, "Acme", "a@acme.example.com")

    assert tokens["token_type"] == "bearer"
    assert tokens["access_token"] and tokens["refresh_token"]
    assert tokens["user"]["role"] == "OWNER"
    assert "password_hash" not in tokens["user"]


def test_login_returns_token_not_user_row(client):
    register(client, "Acme", "a@acme.example.com")

    response = client.post("/auth/login", json={"email": "A@acme.example.com", "password": PASSWORD})

    assert response.status_code == 200
    body = response.json()
    assert "access_token" in body
    assert "password_hash" not in str(body)

    me = client.get("/auth/me", headers=auth_header(body))
    assert me.status_code == 200
    assert me.json()["email"] == "a@acme.example.com"


def test_login_wrong_password(client):
    register(client, "Acme", "a@acme.example.com")

    response = client.post("/auth/login", json={"email": "a@acme.example.com", "password": "WrongPassword1"})

    assert response.status_code == 401


def test_weak_password_rejected(client):
    response = client.post(
        "/auth/register",
        json={"company_name": "Acme", "email": "a@acme.example.com", "password": "short"},
    )

    assert response.status_code == 422


def test_duplicate_company_and_email_give_same_message(client):
    register(client, "Acme", "a@acme.example.com")

    same_company = client.post(
        "/auth/register",
        json={"company_name": "acme", "email": "b@acme.example.com", "password": PASSWORD, "accept_terms": True},
    )
    same_email = client.post(
        "/auth/register",
        json={"company_name": "Other Co", "email": "a@acme.example.com", "password": PASSWORD, "accept_terms": True},
    )

    assert same_company.status_code == same_email.status_code == 400
    assert same_company.json()["detail"] == same_email.json()["detail"]


def test_missing_and_invalid_tokens_are_401(client):
    assert client.get("/products").status_code == 401
    assert client.get("/products", headers={"Authorization": "Bearer nonsense"}).status_code == 401


def test_refresh_token_cannot_be_used_as_access_token(client):
    tokens = register(client, "Acme", "a@acme.example.com")

    response = client.get(
        "/products",
        headers={"Authorization": f"Bearer {tokens['refresh_token']}"},
    )

    assert response.status_code == 401


def test_refresh_rotates_and_detects_reuse(client):
    tokens = register(client, "Acme", "a@acme.example.com")

    first = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert first.status_code == 200
    rotated = first.json()

    # Re-using the old token is treated as theft: everything is revoked.
    reuse = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert reuse.status_code == 401

    after = client.post("/auth/refresh", json={"refresh_token": rotated["refresh_token"]})
    assert after.status_code == 401


def test_concurrent_refresh_with_the_same_token_is_treated_as_reuse(client, monkeypatch):
    """Two refreshes race with one token: the one that loses the atomic claim must not get a second pair."""

    from database.models import RefreshToken
    from database.session import SessionLocal, utcnow
    from security import auth_service

    tokens = register(client, "Acme", "a@acme.example.com")
    original = auth_service._load_refresh

    def load_then_lose_the_race(db, token):
        payload, record = original(db, token)

        with SessionLocal() as other:  # the concurrent request wins and revokes the row first
            other.query(RefreshToken).filter(RefreshToken.id == record.id).update({RefreshToken.revoked_at: utcnow()})
            other.commit()

        return payload, record

    monkeypatch.setattr(auth_service, "_load_refresh", load_then_lose_the_race)
    assert client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401

    # Reuse handling ran: no session of this user is left.
    with SessionLocal() as db:
        assert db.query(RefreshToken).filter(RefreshToken.revoked_at.is_(None)).count() == 0


def test_logout_revokes_refresh_token(client):
    tokens = register(client, "Acme", "a@acme.example.com")

    response = client.post(
        "/auth/logout",
        headers=auth_header(tokens),
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert response.status_code == 204

    again = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert again.status_code == 401


def test_viewer_cannot_write_and_admin_rules(client):
    owner = auth_header(register(client, "Acme", "owner@acme.example.com"))

    created = client.post(
        "/users",
        headers=owner,
        json={"email": "viewer@acme.example.com", "password": PASSWORD, "role": "VIEWER"},
    )
    assert created.status_code == 201

    login = client.post("/auth/login", json={"email": "viewer@acme.example.com", "password": PASSWORD}).json()
    viewer = auth_header(login)

    assert client.get("/products", headers=viewer).status_code == 200
    denied = client.post(
        "/suppliers",
        headers=viewer,
        json={"name": "X", "lead_time": 1, "reliability": 0.9},
    )
    assert denied.status_code == 403
    assert client.get("/audit-logs", headers=viewer).status_code == 403


def test_last_owner_cannot_be_demoted(client):
    tokens = register(client, "Acme", "owner@acme.example.com")
    owner_id = tokens["user"]["id"]

    response = client.patch(
        f"/users/{owner_id}",
        headers=auth_header(tokens),
        json={"role": "VIEWER"},
    )

    assert response.status_code == 400


def test_deactivated_user_loses_access(client):
    owner = auth_header(register(client, "Acme", "owner@acme.example.com"))

    user = client.post(
        "/users",
        headers=owner,
        json={"email": "temp@acme.example.com", "password": PASSWORD, "role": "VIEWER"},
    ).json()

    tokens = client.post("/auth/login", json={"email": "temp@acme.example.com", "password": PASSWORD}).json()

    client.patch(f"/users/{user['id']}", headers=owner, json={"is_active": False})

    assert client.get("/products", headers=auth_header(tokens)).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401
