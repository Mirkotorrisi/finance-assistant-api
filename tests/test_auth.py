"""Authentication: FINANCE_AUTH_MODE off (legacy X-User-Id) and on (users, cookie/bearer sessions, invites, PATs)."""

import time

import pytest
from fastapi.testclient import TestClient

from app import app
from src.auth import tokens
from src.auth.config import reset_secret_cache
from src.auth.service import login_limiter, service_token
from src.config.database import DatabaseConfig

SECRET = "x" * 40
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def auth_env(monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCE_AUTH_MODE", "on")
    monkeypatch.setenv("FINANCE_AUTH_SECRET", SECRET)
    monkeypatch.setenv("FINANCE_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    reset_secret_cache()
    login_limiter.reset()
    yield
    reset_secret_cache()
    login_limiter.reset()


@pytest.fixture
def client(auth_env):
    with TestClient(app) as c:
        yield c


def fresh(client: TestClient) -> TestClient:
    """A second browser: same app, empty cookie jar."""
    c = TestClient(client.app)
    return c


def register(client, email, password="password123", invite=None, **extra):
    body = {"email": email, "password": password, **extra}
    if invite:
        body["invite_code"] = invite
    return client.post("/api/auth/register", json=body)


def cookie_token(client) -> str:
    return client.cookies.get("fa_session")


# ----------------------------------------------------------------------------- mode off

def test_mode_off_keeps_the_legacy_header_identity_and_hides_the_auth_routes(monkeypatch):
    monkeypatch.setenv("FINANCE_AUTH_MODE", "off")
    with TestClient(app) as c:
        assert c.get("/api/auth/status").json() == {"mode": "off", "registration": "open", "has_users": False}
        assert c.post("/api/auth/register", json={"email": "a@b.co", "password": "password123"}).status_code == 409
        assert c.post("/api/auth/login", json={"email": "a@b.co", "password": "password123"}).status_code == 409
        assert c.get("/api/auth/me").status_code == 404
        mine = c.post("/api/workspaces", json={"name": "Mine"}, headers={"X-User-Id": "alice"}).json()
        assert mine["owner_user_id"] == "alice"
        assert c.get("/api/accounts", headers={"X-Workspace-Id": str(mine["id"]), "X-User-Id": "bob"}).status_code == 403


def test_production_forces_auth_on_and_needs_a_long_secret(monkeypatch):
    from src.auth.config import auth_mode, auth_secret

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("FINANCE_AUTH_MODE", "off")
    assert auth_mode() == "on"
    monkeypatch.delenv("FINANCE_AUTH_SECRET", raising=False)
    with pytest.raises(RuntimeError):
        auth_secret()
    monkeypatch.setenv("FINANCE_AUTH_SECRET", "short")
    with pytest.raises(RuntimeError):
        auth_secret()


def test_development_generates_and_persists_a_secret(monkeypatch, tmp_path):
    from src.auth.config import auth_secret

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("FINANCE_AUTH_SECRET", raising=False)
    monkeypatch.setenv("FINANCE_SECRETS_DIR", str(tmp_path / "s"))
    reset_secret_cache()
    first = auth_secret()
    reset_secret_cache()
    assert auth_secret() == first and len(first) >= 32
    assert oct((tmp_path / "s" / "auth-secret").stat().st_mode & 0o777) == "0o600"
    reset_secret_cache()


# ----------------------------------------------------------------------------- registration and login

def test_everything_is_401_without_a_token_and_the_header_is_ignored(client):
    assert client.get("/health").status_code == 200
    assert client.get("/api/auth/status").status_code == 200
    assert client.get("/api/accounts").status_code == 401
    assert client.get("/api/workspaces", headers={"X-User-Id": "alice"}).status_code == 401
    assert client.get("/api/auth/me").status_code == 401


def test_first_user_becomes_admin_and_adopts_the_unowned_workspaces(client):
    assert client.get("/api/auth/status").json()["registration"] == "open"
    res = register(client, "Admin@Example.com", display_name="Mirko")
    assert res.status_code == 201, res.text
    me = res.json()
    assert me["is_admin"] is True and me["email"] == "admin@example.com" and me["display_name"] == "Mirko"
    assert cookie_token(client)
    assert client.get("/api/auth/me").json()["id"] == me["id"]  # the cookie works
    workspaces = client.get("/api/workspaces").json()
    assert len(workspaces) == 1 and workspaces[0]["owner_user_id"] == me["id"]  # "Personale" is now the admin's
    assert client.get("/api/auth/status").json()["registration"] == "invite"
    # the same token works as a bearer, without the cookie
    bearer = fresh(client)
    assert bearer.get("/api/auth/me", headers={"Authorization": f"Bearer {cookie_token(client)}"}).json()["id"] == me["id"]


def test_later_registrations_need_a_valid_invite(client):
    register(client, "admin@x.it")
    other = fresh(client)
    assert register(other, "bob@x.it").status_code == 403
    assert register(other, "bob@x.it", invite="nope").status_code == 403
    invite = client.post("/api/auth/invites", json={}, headers=SAME_ORIGIN).json()
    assert register(other, "bob@x.it", invite=invite["code"]).status_code == 201
    assert other.get("/api/auth/me").json()["is_admin"] is False
    # used once
    third = fresh(client)
    assert register(third, "carol@x.it", invite=invite["code"]).status_code == 403
    used = [i for i in client.get("/api/auth/invites").json() if i["code"] == invite["code"]][0]
    assert used["used_by"] == other.get("/api/auth/me").json()["id"]
    # bound to an email
    bound = client.post("/api/auth/invites", json={"email": "dave@x.it"}, headers=SAME_ORIGIN).json()
    assert register(third, "carol@x.it", invite=bound["code"]).status_code == 403
    assert register(third, "DAVE@x.it", invite=bound["code"]).status_code == 201
    # expired
    from src.database.init import get_unscoped_session
    from src.database.models import Invite
    from datetime import timedelta
    from src.clock import utc_now

    old = client.post("/api/auth/invites", json={"expires_days": 1}, headers=SAME_ORIGIN).json()
    s = get_unscoped_session()
    s.get(Invite, old["code"]).expires_at = utc_now() - timedelta(days=1)
    s.commit()
    s.close()
    assert register(fresh(client), "erin@x.it", invite=old["code"]).status_code == 403
    # duplicate email
    dup = client.post("/api/auth/invites", json={}, headers=SAME_ORIGIN).json()
    assert register(fresh(client), "bob@x.it", invite=dup["code"]).status_code == 409
    # only the admin manages invites
    assert other.get("/api/auth/invites").status_code == 403
    assert other.get("/api/auth/users").status_code == 403
    assert len(client.get("/api/auth/users").json()) == 3


def test_login_wrong_password_is_401_and_is_rate_limited(client):
    register(client, "admin@x.it", password="correct-horse")
    other = fresh(client)
    assert other.post("/api/auth/login", json={"email": "admin@x.it", "password": "wrong"}).status_code == 401
    assert other.post("/api/auth/login", json={"email": "nobody@x.it", "password": "wrong"}).status_code == 401
    assert other.post("/api/auth/login", json={"email": "admin@x.it", "password": "correct-horse"}).status_code == 200
    assert other.get("/api/auth/me").json()["email"] == "admin@x.it"
    login_limiter.reset()
    for _ in range(10):
        other.post("/api/auth/login", json={"email": "admin@x.it", "password": "wrong"})
    assert other.post("/api/auth/login", json={"email": "admin@x.it", "password": "correct-horse"}).status_code == 429


def test_short_passwords_and_bad_emails_are_refused(client):
    assert register(client, "not-an-email", password="password123").status_code == 422
    assert register(client, "a@b.co", password="short").status_code == 422


# ----------------------------------------------------------------------------- cookie rules

def test_cookie_writes_need_a_same_origin_signal(client):
    register(client, "admin@x.it")
    body = {"name": "Main", "account_type": "checking"}
    assert client.post("/api/accounts", json=body).status_code == 403  # neither header: refused
    assert client.post("/api/accounts", json=body, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post("/api/accounts", json=body, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/accounts", json=body, headers=SAME_ORIGIN).status_code == 201
    assert client.post("/api/accounts", json=body, headers={"Origin": "http://localhost:3000"}).status_code == 201
    assert client.get("/api/accounts").status_code == 200  # reads never need it
    # a bearer never needs it
    token = cookie_token(client)
    assert fresh(client).post("/api/accounts", json=body, headers={"Authorization": f"Bearer {token}"}).status_code == 201


def test_the_session_cookie_is_httponly_and_renewed_past_half_life(client):
    res = register(client, "admin@x.it")
    set_cookie = res.headers["set-cookie"].lower()
    assert "httponly" in set_cookie and "samesite=lax" in set_cookie and "path=/" in set_cookie
    me = res.json()
    old = tokens.issue(me["id"], "session", 14 * 86400, ver=1, now=int(time.time()) - 10 * 86400)
    browser = fresh(client)
    res = browser.get("/api/auth/me", headers={"Cookie": f"fa_session={old}"})
    assert res.status_code == 200 and "fa_session=" in res.headers.get("set-cookie", "")
    renewed = res.headers["set-cookie"].split("fa_session=", 1)[1].split(";", 1)[0]
    assert renewed != old and tokens.verify(renewed).remaining() > 13 * 86400
    # a young cookie is left alone
    res = client.get("/api/auth/me")
    assert "set-cookie" not in res.headers


def test_logout_clears_the_cookie_and_logout_all_kills_old_tokens(client):
    register(client, "admin@x.it")
    token = cookie_token(client)
    res = client.post("/api/auth/logout", headers=SAME_ORIGIN)
    assert "fa_session=" in res.headers["set-cookie"] and ("max-age=0" in res.headers["set-cookie"].lower() or "expires=" in res.headers["set-cookie"].lower())
    assert client.get("/api/auth/me").status_code == 401
    # the token itself is still valid (stateless) until logout-all
    auth = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/auth/me", headers=auth).status_code == 200
    assert client.post("/api/auth/logout-all", headers=auth).status_code == 200
    assert client.get("/api/auth/me", headers=auth).status_code == 401
    res = client.post("/api/auth/login", json={"email": "admin@x.it", "password": "password123"})
    assert res.status_code == 200 and client.get("/api/auth/me").status_code == 200


def test_changing_the_password_invalidates_the_other_sessions(client):
    register(client, "admin@x.it")
    old = cookie_token(client)
    res = client.post("/api/auth/password", json={"current_password": "wrong", "new_password": "newpassword1"}, headers=SAME_ORIGIN)
    assert res.status_code == 403
    res = client.post("/api/auth/password", json={"current_password": "password123", "new_password": "newpassword1"}, headers=SAME_ORIGIN)
    assert res.status_code == 200
    assert client.get("/api/auth/me").status_code == 200  # this browser got a new cookie
    assert fresh(client).get("/api/auth/me", headers={"Authorization": f"Bearer {old}"}).status_code == 401
    assert fresh(client).post("/api/auth/login", json={"email": "admin@x.it", "password": "newpassword1"}).status_code == 200


# ----------------------------------------------------------------------------- personal access tokens

def test_personal_access_tokens(client):
    me = register(client, "admin@x.it").json()
    res = client.post("/api/auth/tokens", json={"name": "plugin", "days": 30}, headers=SAME_ORIGIN)
    assert res.status_code == 201, res.text
    created = res.json()
    pat = created["token"]
    assert pat and tokens.verify(pat).kind == "pat"
    listed = client.get("/api/auth/tokens").json()
    assert [t["name"] for t in listed] == ["plugin"] and "token" not in listed[0] or listed[0]["token"] is None
    script = fresh(client)
    auth = {"Authorization": f"Bearer {pat}"}
    assert script.get("/api/auth/me", headers=auth).json()["id"] == me["id"]
    assert script.get("/api/accounts", headers=auth).status_code == 200
    assert client.get("/api/auth/tokens").json()[0]["last_used_at"] is not None
    assert client.delete(f"/api/auth/tokens/{created['id']}", headers=SAME_ORIGIN).status_code == 200
    assert script.get("/api/auth/me", headers=auth).status_code == 401
    assert client.delete("/api/auth/tokens/unknown", headers=SAME_ORIGIN).status_code == 404
    # a forged token (other secret) or a token without jti row is refused
    bad = fresh(client)
    assert bad.get("/api/auth/me", headers={"Authorization": "Bearer not.a.jwt"}).status_code == 401
    import jwt

    forged = jwt.encode({"sub": me["id"], "kind": "session", "iat": 1, "exp": int(time.time()) + 100, "ver": 1}, "other-secret-that-is-long-enough-xx", algorithm="HS256")
    assert bad.get("/api/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    unsigned = jwt.encode({"sub": me["id"], "kind": "session", "iat": 1, "exp": int(time.time()) + 100, "ver": 1}, "", algorithm="none")
    assert bad.get("/api/auth/me", headers={"Authorization": f"Bearer {unsigned}"}).status_code == 401


# ----------------------------------------------------------------------------- isolation and service tokens

def test_users_cannot_reach_each_other_and_service_tokens_can(client):
    admin = register(client, "admin@x.it").json()
    invite = client.post("/api/auth/invites", json={}, headers=SAME_ORIGIN).json()["code"]
    bob = fresh(client)
    bob_me = register(bob, "bob@x.it", invite=invite).json()
    mine = client.get("/api/workspaces").json()[0]
    theirs = bob.post("/api/workspaces", json={"name": "Bob"}, headers=SAME_ORIGIN).json()
    assert theirs["owner_user_id"] == bob_me["id"]
    assert [w["id"] for w in bob.get("/api/workspaces").json()] == [theirs["id"]]  # not the admin's
    assert bob.get("/api/accounts", headers={"X-Workspace-Id": str(mine["id"])}).status_code == 403
    assert bob.get(f"/api/workspaces/{mine['id']}").status_code == 403
    assert client.get("/api/accounts", headers={"X-Workspace-Id": str(theirs['id'])}).status_code == 403
    # preferences are personal
    assert client.get(f"/api/preferences/{admin['id']}").status_code == 200
    assert client.get(f"/api/preferences/{bob_me['id']}").status_code == 403
    assert bob.put(f"/api/preferences/{admin['id']}", json={"notes": "x"}, headers=SAME_ORIGIN).status_code == 403
    # system routes: users no, service yes
    assert client.get("/api/bank-connections/due").status_code == 403
    gateway = fresh(client)
    svc = {"Authorization": f"Bearer {service_token(None)}"}
    assert gateway.get("/api/bank-connections/due", headers=svc).status_code == 200
    assert gateway.get("/api/bank-connections/expiring", headers=svc).status_code == 200
    # a service token acts on any workspace and may attribute writes to a user
    assert gateway.get("/api/accounts", headers={**svc, "X-Workspace-Id": str(theirs["id"])}).status_code == 200
    assert gateway.get("/api/accounts", headers={**svc, "X-Workspace-Id": str(mine["id"])}).status_code == 200
    assert gateway.get(f"/api/preferences/{bob_me['id']}", headers=svc).status_code == 200
    res = gateway.post(
        "/api/chat-sessions/s-1/messages", json={"role": "user", "content": "ciao"},
        headers={**svc, "X-Workspace-Id": str(theirs["id"]), "X-User-Id": bob_me["id"]},
    )
    assert res.status_code == 201, res.text
    listed = bob.get("/api/chat-sessions", headers={"X-Workspace-Id": str(theirs["id"])}).json()
    listed = listed["sessions"] if isinstance(listed, dict) else listed
    assert [s["id"] for s in listed] == ["s-1"]
    # a service token for a user acts as that user
    as_bob = {"Authorization": f"Bearer {service_token(bob_me['id'])}"}
    assert [w["id"] for w in gateway.get("/api/workspaces", headers=as_bob).json()] == [theirs["id"]]
    assert gateway.get("/api/accounts", headers=as_bob).status_code == 200  # Bob's default project
    assert gateway.get(f"/api/preferences/{admin['id']}", headers=as_bob).status_code == 403
    # a service token has no /me, and a session token is not a service token
    assert gateway.get("/api/auth/me", headers=svc).status_code == 401


def test_a_stale_cookie_does_not_block_login_or_status(client):
    me = register(client, "admin@x.it").json()
    browser = fresh(client)
    stale = {"Cookie": "fa_session=" + tokens.issue(me["id"], "session", 10, ver=1, now=int(time.time()) - 100)}
    assert browser.get("/api/auth/status", headers=stale).status_code == 200
    assert browser.get("/api/accounts", headers=stale).status_code == 401
    assert browser.post("/api/auth/login", json={"email": "admin@x.it", "password": "password123"}, headers=stale).status_code == 200


def test_disabled_users_are_locked_out(client):
    me = register(client, "admin@x.it").json()
    from src.database.init import get_unscoped_session
    from src.database.models import User

    s = get_unscoped_session()
    s.get(User, me["id"]).disabled = True
    s.commit()
    s.close()
    assert client.get("/api/auth/me").status_code == 401
    assert fresh(client).post("/api/auth/login", json={"email": "admin@x.it", "password": "password123"}).status_code == 401


# ----------------------------------------------------------------------------- DATABASE_URL

def test_database_url_selects_postgres_and_is_normalised(monkeypatch):
    monkeypatch.delenv("FINANCE_DB", raising=False)
    monkeypatch.delenv("DB_HOST", raising=False)
    monkeypatch.delenv("DB_PASSWORD", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert DatabaseConfig.mode() == "sqlite"
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@host:5432/db?sslmode=require")
    assert DatabaseConfig.mode() == "postgres"
    assert DatabaseConfig.get_database_url() == "postgresql://u:p@host:5432/db?sslmode=require"
    assert DatabaseConfig.resolve_url() == "postgresql://u:p@host:5432/db?sslmode=require"
