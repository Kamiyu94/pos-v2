import httpx
import pytest
from conftest import OWNER, WORKER

from pos_v2 import auth
from pos_v2.api import create_app
from pos_v2.contracts import DomainError
from pos_v2.db import connection

ORIGIN = "https://pos.test"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(database):
    transport = httpx.ASGITransport(app=create_app(database, ORIGIN))
    async with httpx.AsyncClient(
        transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}
    ) as api:
        yield api


@pytest.mark.anyio
async def test_cookie_session_and_logout(client, database):
    assert (await client.get("/api/me")).status_code == 401
    assert (await client.get("/api/health")).json() == {"status": "ok", "environment": "test"}
    creds = {"username": "owner", "password": OWNER}
    assert (await client.post("/api/login", json=dict(creds, password="wrong"))).status_code == 401
    response = await client.post("/api/login", json=creds)
    assert response.status_code == 200 and response.json()["username"] == "owner"
    assert response.headers["cache-control"] == "no-store"
    cookie = response.headers["set-cookie"].lower()
    assert all(
        part in cookie for part in ("secure", "httponly", "samesite=strict", "path=/", "max-age=")
    )
    assert "domain=" not in cookie
    token = client.cookies[auth.COOKIE]
    with connection(database) as db:
        assert db.execute("SELECT token_hash FROM sessions").fetchone()[0] == auth.token_hash(token)
        stored = db.execute("SELECT password_hash FROM users WHERE username='owner'").fetchone()[0]
        assert stored.startswith("pbkdf2-sha256$") and OWNER not in stored
        assert auth.matches(OWNER, stored) and auth.hash_password(OWNER) != stored
    assert (await client.get("/api/me")).json() == response.json()
    assert (await client.post("/api/logout")).status_code == 204
    assert (
        await client.get("/api/me", headers={"cookie": f"{auth.COOKIE}={token}"})
    ).status_code == 401


@pytest.mark.anyio
async def test_credentials_never_echo_and_origin(client):
    data = {"username": "worker", "password": WORKER}
    for host in ("http://pos.test", "https://foreign.test"):
        assert (await client.post(host + "/api/login", json=data)).status_code == 403
    for origin in ("null", "", "https://foreign.test"):
        assert (
            await client.post("/api/login", json=data, headers={"origin": origin})
        ).status_code == 403
    response = await client.post("/api/login", json=dict(data, unexpected=WORKER))
    assert response.status_code == 422 and WORKER not in response.text
    for _ in range(19):
        await client.post("/api/login", json={})
    assert (await client.post("/api/login", json=data)).status_code == 429


@pytest.mark.anyio
async def test_account_confirmation_revocation(client, database):
    change = "/api/accounts/worker/password"
    update = {"owner_password": OWNER, "new_password": "新合成測試密碼-123"}
    assert (await client.post(change, json=update)).status_code == 401
    worker = {"username": "worker", "password": WORKER}
    await client.post("/api/login", json=worker)
    token = client.cookies[auth.COOKIE]
    assert (await client.post(change, json=update)).status_code == 403
    client.cookies.clear()
    await client.post("/api/login", json={"username": "owner", "password": OWNER})
    assert (await client.post(change, json={"new_password": "password-1"})).status_code == 422
    assert (await client.post(change, json=dict(update, owner_password="bad"))).status_code == 403
    with connection(database) as db:
        assert auth.current(db, token)["username"] == "worker"
    for secret, code in [(OWNER, "PASSWORDS_MUST_DIFFER"), (WORKER, "PASSWORD_UNCHANGED")]:
        response = await client.post(change, json=dict(update, new_password=secret))
        assert response.json()["error"] == code
        assert secret not in response.text
    assert (await client.post(change, json=update)).status_code == 204
    with connection(database) as db, pytest.raises(DomainError, match="LOGIN_REQUIRED"):
        auth.current(db, token)
    assert (await client.post("/api/login", json=worker)).status_code == 401
    assert (
        await client.post("/api/login", json=dict(worker, password=update["new_password"]))
    ).status_code == 200


def test_sensitive_actions_and_expiry(database):
    with connection(database, write=True) as db:
        owner = auth.login(db, "owner", OWNER, None)
        worker = auth.login(db, "worker", WORKER, None)
        for action in auth.SensitiveAction:
            for token, pw, code in [
                (None, OWNER, "LOGIN_REQUIRED"),
                (worker, OWNER, "OWNER_REQUIRED"),
                (owner, None, "OWNER_CONFIRMATION_FAILED"),
                (owner, WORKER, "OWNER_CONFIRMATION_FAILED"),
            ]:
                with pytest.raises(DomainError, match=code):
                    auth.require_owner(db, token, action, pw)
            assert auth.require_owner(db, owner, action, OWNER) == auth.current(db, owner)["id"]
        db.execute("UPDATE sessions SET expires_at=0")
        with pytest.raises(DomainError, match="LOGIN_REQUIRED"):
            auth.current(db, owner)
