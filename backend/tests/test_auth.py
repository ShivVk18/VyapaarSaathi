from datetime import timedelta
from uuid import UUID, uuid4

import jwt
import pytest
from sqlmodel import select

from src.core.config import settings
from src.core.passwords import hash_password, password_problems, verify_password
from src.core.tokens import create_access_token, hash_refresh_token
from src.models.audit_log import AuditLog
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.refresh_session import RefreshSession, RevocationReason
from src.models.user import User, UserRole
from tests.conftest import make_distributor


AUTH = "/api/v1/auth"
PASSWORD = "Sab-Kuch-Sahi-2026!"
NEW_PASSWORD = "Naya-Majboot-Pass-77#"


def code(response) -> str:
    return response.json()["detail"]["code"]


@pytest.fixture()
def account(session):
    """An active OWNER with a real password hash."""
    distributor = make_distributor(session)
    user = User(distributor_id=distributor.id, name="Ravi Kumar", email="Ravi@Example.com",
                password_hash=hash_password(PASSWORD), role=UserRole.OWNER)
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def login(client, user, password=PASSWORD, **overrides):
    body = {"distributor_id": str(user.distributor_id), "email": user.email, "password": password}
    return client.post(f"{AUTH}/login", json={**body, **overrides})


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def me(client, token):
    return client.get(f"{AUTH}/me", headers=bearer(token))


# --- password hashing -------------------------------------------------------------

def test_password_hashing_uses_argon2id_and_verifies():
    hashed = hash_password(PASSWORD)
    assert hashed.startswith("$argon2id$")
    assert PASSWORD not in hashed
    assert hashed != hash_password(PASSWORD)  # salted
    assert verify_password(PASSWORD, hashed)
    assert not verify_password(PASSWORD + "x", hashed)
    assert not verify_password(PASSWORD, "not-a-real-hash")  # malformed: False, no exception


@pytest.mark.parametrize("password", [
    "Short1!", "alllowercaseletters", "ALLUPPER12345", "aaaaaaaaaaaA1!", "x" * 129 + "A1!",
    "password1234",
])
def test_weak_passwords_rejected(password):
    assert password_problems(password)


def test_password_must_not_contain_personal_data():
    assert password_problems("Ravikumar-2026!", email="ravikumar@example.com")
    assert password_problems(PASSWORD) == []


# --- login --------------------------------------------------------------------------

def test_successful_login_and_profile(client, session, account):
    response = login(client, account)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["token_type"] == "bearer"
    assert 0 < body["expires_in"] <= settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60

    claims = jwt.decode(body["access_token"], options={"verify_signature": False})
    assert claims["sub"] == str(account.id)
    assert claims["distributor_id"] == str(account.distributor_id)
    assert claims["role"] == "OWNER"
    assert claims["iss"] == settings.JWT_ISSUER and claims["aud"] == settings.JWT_AUDIENCE
    assert claims["jti"] and claims["exp"] - claims["iat"] == settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60

    profile = me(client, body["access_token"])
    assert profile.status_code == 200
    data = profile.json()
    assert data["id"] == str(account.id) and data["role"] == "OWNER"
    assert "password_hash" not in data and "password" not in str(data).lower()
    assert "audit:read" in data["permissions"]

    # Only a hash of the refresh token is stored.
    row = session.exec(select(RefreshSession).where(RefreshSession.user_id == account.id)).one()
    assert row.token_hash == hash_refresh_token(body["refresh_token"])
    assert body["refresh_token"] not in row.token_hash


def test_login_email_is_case_insensitive(client, account):
    assert login(client, account, email="ravi@example.COM").status_code == 200


@pytest.mark.parametrize("change", ["password", "email", "distributor"])
def test_invalid_credentials_are_indistinguishable(client, session, account, change):
    overrides = {
        "password": {"password": "Wrong-Password-123!"},
        "email": {"email": "nobody@example.com"},
        # Correct credentials, wrong tenant: the user belongs to another distributor.
        "distributor": {"distributor_id": str(make_distributor(session).id)},
    }[change]
    response = login(client, account, **overrides)
    assert response.status_code == 401
    assert response.json() == {"detail": {"code": "INVALID_CREDENTIALS", "message": "Invalid credentials"}}
    assert response.headers["www-authenticate"] == "Bearer"


def test_inactive_user_rejected(client, session, account):
    token = login(client, account).json()["access_token"]
    account.is_active = False
    session.add(account)
    session.commit()

    assert code(login(client, account)) == "INVALID_CREDENTIALS"
    assert me(client, token).status_code == 401  # existing tokens stop working too


def test_inactive_distributor_rejected(client, session, account):
    token = login(client, account).json()["access_token"]
    distributor = session.get(Distributor, account.distributor_id)
    distributor.is_active = False
    session.add(distributor)
    session.commit()

    assert code(login(client, account)) == "INVALID_CREDENTIALS"
    assert me(client, token).status_code == 401


def test_login_validates_input(client, account):
    assert client.post(f"{AUTH}/login", json={"password": PASSWORD}).status_code == 422
    assert client.post(f"{AUTH}/login", json={"email": account.email}).status_code == 422
    assert login(client, account, role="OWNER").status_code == 422  # extra fields forbidden


# --- access token validation ----------------------------------------------------------

def test_missing_and_malformed_tokens(client, account):
    assert client.get(f"{AUTH}/me").status_code == 401
    assert client.get(f"{AUTH}/me", headers={"Authorization": "Bearer"}).status_code == 401
    assert client.get(f"{AUTH}/me", headers={"Authorization": "Basic abc"}).status_code == 401
    assert me(client, "not.a.jwt").status_code == 401


def test_expired_access_token(client, account):
    tokens = login(client, account).json()
    sid = jwt.decode(tokens["access_token"], options={"verify_signature": False})["sid"]
    expired, _ = create_access_token(
        user_id=account.id, distributor_id=account.distributor_id, role="OWNER",
        session_family_id=UUID(sid), now=utc_now() - timedelta(hours=1),
    )
    response = me(client, expired)
    assert response.status_code == 401
    assert code(response) == "NOT_AUTHENTICATED"


def _forge(account, sid, *, key=None, algorithm="HS256", **overrides):
    now = utc_now()
    claims = {
        "iss": settings.JWT_ISSUER, "aud": settings.JWT_AUDIENCE, "sub": str(account.id),
        "distributor_id": str(account.distributor_id), "role": "OWNER", "sid": sid,
        "jti": uuid4().hex, "typ": "access", "iat": now, "nbf": now, "exp": now + timedelta(minutes=5),
        **overrides,
    }
    secret = key if key is not None else settings.JWT_SECRET_KEY.get_secret_value()
    return jwt.encode(claims, secret, algorithm=algorithm)


def test_invalid_signature_and_claims_rejected(client, account):
    tokens = login(client, account).json()
    sid = jwt.decode(tokens["access_token"], options={"verify_signature": False})["sid"]

    assert me(client, _forge(account, sid)).status_code == 200  # control: a correct token works
    for token in (
        _forge(account, sid, key="a-completely-different-secret-key-0123456789"),
        _forge(account, sid, iss="someone-else"),
        _forge(account, sid, aud="another-app"),
        _forge(account, sid, typ="refresh"),
        _forge(account, sid, algorithm="HS512"),          # not the configured algorithm
        _forge(account, sid, key="", algorithm="none"),   # unsigned
        _forge(account, str(uuid4())),                    # unknown session family
        _forge(account, sid, sub=str(uuid4())),           # unknown user
        _forge(account, sid, distributor_id=str(uuid4())),  # tenant claim mismatch
    ):
        assert me(client, token).status_code == 401
    assert me(client, tokens["refresh_token"]).status_code == 401  # refresh token is not a bearer token


# --- refresh rotation and reuse ----------------------------------------------------------

def refresh(client, token):
    return client.post(f"{AUTH}/refresh", json={"refresh_token": token})


def test_refresh_rotates_tokens(client, session, account):
    first = login(client, account).json()
    response = refresh(client, first["refresh_token"])
    assert response.status_code == 200
    second = response.json()
    assert second["refresh_token"] != first["refresh_token"]
    assert me(client, second["access_token"]).status_code == 200

    old = session.exec(select(RefreshSession).where(
        RefreshSession.token_hash == hash_refresh_token(first["refresh_token"]))).one()
    new = session.exec(select(RefreshSession).where(
        RefreshSession.token_hash == hash_refresh_token(second["refresh_token"]))).one()
    assert old.revoked_reason == RevocationReason.ROTATED and old.replaced_by_id == new.id
    assert old.family_id == new.family_id and new.revoked_at is None


def test_refresh_token_reuse_revokes_family(client, session, account):
    first = login(client, account).json()
    second = refresh(client, first["refresh_token"]).json()

    reused = refresh(client, first["refresh_token"])   # an attacker replays the old token
    assert reused.status_code == 401
    assert code(reused) == "INVALID_REFRESH_TOKEN"

    # The legitimate client's newer tokens are now dead too.
    assert refresh(client, second["refresh_token"]).status_code == 401
    assert me(client, second["access_token"]).status_code == 401

    rows = session.exec(select(RefreshSession).where(RefreshSession.user_id == account.id)).all()
    assert {r.revoked_reason for r in rows} == {RevocationReason.ROTATED, RevocationReason.REUSE_DETECTED}
    assert session.exec(select(AuditLog).where(AuditLog.action == "auth.refresh_token_reused",
                                               AuditLog.distributor_id == account.distributor_id)).one()


def test_other_sessions_survive_reuse_in_one_family(client, account):
    phone = login(client, account).json()
    laptop = login(client, account).json()
    refresh(client, phone["refresh_token"])
    refresh(client, phone["refresh_token"])  # reuse in the phone's family
    assert me(client, laptop["access_token"]).status_code == 200


def test_invalid_and_expired_refresh_tokens(client, session, account):
    assert refresh(client, "x" * 64).status_code == 401
    tokens = login(client, account).json()
    row = session.exec(select(RefreshSession).where(
        RefreshSession.token_hash == hash_refresh_token(tokens["refresh_token"]))).one()
    row.expires_at = utc_now() - timedelta(seconds=1)
    session.add(row)
    session.commit()
    assert refresh(client, tokens["refresh_token"]).status_code == 401


def test_refresh_rejected_for_disabled_account(client, session, account):
    tokens = login(client, account).json()
    account.is_active = False
    session.add(account)
    session.commit()
    assert refresh(client, tokens["refresh_token"]).status_code == 401


# --- logout ------------------------------------------------------------------------------

def test_logout_revokes_session_immediately(client, account):
    tokens = login(client, account).json()
    response = client.post(f"{AUTH}/logout", json={"refresh_token": tokens["refresh_token"]})
    assert response.status_code == 204

    assert refresh(client, tokens["refresh_token"]).status_code == 401
    assert me(client, tokens["access_token"]).status_code == 401  # no 15-minute grace period
    # Idempotent, and no oracle for unknown tokens.
    assert client.post(f"{AUTH}/logout", json={"refresh_token": tokens["refresh_token"]}).status_code == 204
    assert client.post(f"{AUTH}/logout", json={"refresh_token": "unknown"}).status_code == 204


# --- password change ------------------------------------------------------------------------

def change(client, token, current, new):
    return client.post(f"{AUTH}/change-password", headers=bearer(token),
                       json={"current_password": current, "new_password": new})


def test_change_password(client, session, account):
    tokens = login(client, account).json()
    other_device = login(client, account).json()

    assert change(client, tokens["access_token"], PASSWORD, NEW_PASSWORD).status_code == 204

    session.refresh(account)
    assert account.password_hash.startswith("$argon2id$")
    assert verify_password(NEW_PASSWORD, account.password_hash)
    # Every session ended, including the one that made the change.
    for t in (tokens, other_device):
        assert me(client, t["access_token"]).status_code == 401
        assert refresh(client, t["refresh_token"]).status_code == 401
    assert login(client, account).status_code == 401
    assert login(client, account, password=NEW_PASSWORD).status_code == 200


def test_change_password_rejections(client, account):
    token = login(client, account).json()["access_token"]
    wrong = change(client, token, "Not-My-Password-1!", NEW_PASSWORD)
    assert wrong.status_code == 401 and code(wrong) == "INVALID_CREDENTIALS"

    weak = change(client, token, PASSWORD, "short")
    assert weak.status_code == 422 and code(weak) == "WEAK_PASSWORD"
    assert weak.json()["detail"]["reasons"]

    same = change(client, token, PASSWORD, PASSWORD)
    assert same.status_code == 422
    assert me(client, token).status_code == 200  # failed attempts do not end the session

    assert client.post(f"{AUTH}/change-password",
                       json={"current_password": PASSWORD, "new_password": NEW_PASSWORD}).status_code == 401


def test_password_change_is_audited_without_secrets(client, session, account):
    token = login(client, account).json()["access_token"]
    change(client, token, PASSWORD, NEW_PASSWORD)
    entry = session.exec(select(AuditLog).where(AuditLog.action == "auth.password_changed",
                                                AuditLog.entity_id == str(account.id))).one()
    dumped = str(entry.new_values) + str(entry.old_values)
    assert NEW_PASSWORD not in dumped and PASSWORD not in dumped and "argon2" not in dumped


# --- tenant identity comes only from the token -----------------------------------------------

def test_spoofed_tenant_headers_are_ignored(client, session, headers, other_headers):
    client.post("/api/v1/retailers/", json={"name": "Mine", "phone": "9000000001"}, headers=headers)
    spoofed = {**other_headers, "X-Distributor-ID": headers["X-Distributor-ID"],
               "X-User-ID": headers["X-User-ID"]}
    assert client.get("/api/v1/retailers/", headers=spoofed).json() == []
    created = client.post("/api/v1/retailers/", json={"name": "Theirs", "phone": "9000000002"},
                          headers=spoofed).json()
    assert created["distributor_id"] == other_headers["X-Distributor-ID"]
