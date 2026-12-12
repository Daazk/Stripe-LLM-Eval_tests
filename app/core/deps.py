"""Зависимости FastAPI: кто делает запрос."""

from fastapi import Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models import User, UserSession
from app.core.security import hash_token


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Пользователь по cookie сессии. Нет cookie, сессия неизвестна или истекла: 401."""
    token = request.cookies.get(settings.session_cookie)
    if not token:
        raise HTTPException(401, "Требуется вход")

    session = db.scalar(
        select(UserSession).where(
            UserSession.token_hash == hash_token(token),
            UserSession.expires_at > func.now(),
        )
    )
    if session is None:
        raise HTTPException(401, "Сессия недействительна или истекла")
    return session.user


def require_admin(user: User = Depends(get_current_user)) -> User:
    """Проверка роли выполняется на сервере: скрыть кнопку во фронтенде недостаточно."""
    if not user.is_admin:
        raise HTTPException(403, "Недостаточно прав")
    return user
