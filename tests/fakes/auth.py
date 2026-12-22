"""Пользователи и сессии для тестов API: создаются прямо в БД, cookie берётся как у настоящего входа."""

from datetime import datetime, timedelta, timezone

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import hash_password, hash_token, new_session_token
from app.models import User, UserSession


def make_user(email: str = "buyer@example.com", name: str = "Покупатель", admin: bool = False, password: str = "correct-horse-battery"):
    """Возвращает (id пользователя, cookies для TestClient)."""
    token = new_session_token()
    with SessionLocal() as db:
        user = User(email=email, name=name, password_hash=hash_password(password), is_admin=admin)
        db.add(user)
        db.commit()
        db.add(UserSession(user_id=user.id, token_hash=hash_token(token), expires_at=datetime.now(timezone.utc) + timedelta(hours=1)))
        db.commit()
        return user.id, {settings.session_cookie: token}
