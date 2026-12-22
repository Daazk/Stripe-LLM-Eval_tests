"""Регистрация, вход, выход: хранение паролей и сессий, лимиты, одинаковые ответы для «нет email» и «неверный пароль»."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import hash_token
from app.main import app
from app.models import User, UserSession

client = TestClient(app)
GOOD = {"name": "Иван", "email": "Ivan@Example.com", "password": "long-enough-pass-1"}


def register(**over):
    return client.post("/api/auth/register", json={**GOOD, **over})


def test_register_creates_user_session_and_secure_cookie():
    r = register()
    assert r.status_code == 201 and r.json()["email"] == "ivan@example.com" and "password" not in r.text
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    token = r.cookies[settings.session_cookie]
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == "ivan@example.com"))
        assert user.password_hash.startswith("$argon2id$")  # пароль только в виде хеша
        sess = db.scalar(select(UserSession).where(UserSession.user_id == user.id))
        assert sess.token_hash == hash_token(token) and token not in sess.token_hash  # токен в БД только хешем


def test_registered_user_is_logged_in():
    token = register().cookies[settings.session_cookie]
    assert client.get("/api/auth/me", cookies={settings.session_cookie: token}).json()["name"] == "Иван"


def test_duplicate_email_is_409_case_insensitive():
    register()
    assert register(email="IVAN@example.com").status_code == 409


@pytest.mark.parametrize("over", [{"password": "short"}, {"email": "no-at"}, {"name": "   "}, {"password": "x" * 129}])
def test_register_validation(over):
    assert register(**over).status_code == 422


def test_login_ok_and_wrong_password_and_unknown_email_look_identical():
    register()
    assert client.post("/api/auth/login", json={"email": "ivan@example.com", "password": GOOD["password"]}).status_code == 200
    bad = client.post("/api/auth/login", json={"email": "ivan@example.com", "password": "wrong-password-1"})
    unknown = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong-password-1"})
    assert bad.status_code == unknown.status_code == 401 and bad.json() == unknown.json()


def test_login_locks_after_five_failures_with_retry_after():
    register()
    for _ in range(5):
        assert client.post("/api/auth/login", json={"email": "ivan@example.com", "password": "wrong-password-1"}).status_code == 401
    r = client.post("/api/auth/login", json={"email": "ivan@example.com", "password": GOOD["password"]})  # даже верный пароль
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0


def test_successful_login_resets_failure_counter():
    register()
    for _ in range(4):
        client.post("/api/auth/login", json={"email": "ivan@example.com", "password": "wrong-password-1"})
    assert client.post("/api/auth/login", json={"email": "ivan@example.com", "password": GOOD["password"]}).status_code == 200
    for _ in range(4):
        assert client.post("/api/auth/login", json={"email": "ivan@example.com", "password": "wrong-password-1"}).status_code == 401


def test_register_limit_per_ip():
    for i in range(settings.register_per_ip_per_hour):
        assert register(email=f"u{i}@example.com").status_code == 201
    assert register(email="late@example.com").status_code == 429


def test_me_requires_valid_session():
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me", cookies={settings.session_cookie: "garbage"}).status_code == 401


def test_logout_revokes_token_on_server():
    token = register().cookies[settings.session_cookie]
    cookies = {settings.session_cookie: token}
    assert client.post("/api/auth/logout", cookies=cookies).status_code == 204
    assert client.get("/api/auth/me", cookies=cookies).status_code == 401  # украденный токен после выхода не работает


def test_expired_session_is_rejected():
    from sqlalchemy import text

    token = register().cookies[settings.session_cookie]
    with SessionLocal() as db:
        db.execute(text("UPDATE sessions SET expires_at = now() - interval '1 minute'"))
        db.commit()
    assert client.get("/api/auth/me", cookies={settings.session_cookie: token}).status_code == 401
