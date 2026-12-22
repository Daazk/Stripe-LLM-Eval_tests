"""Зависимости FastAPI: кто делает запрос."""

from fastapi import Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_async_db, get_db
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


def get_optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    """Вошедший пользователь или None (для форм, открытых и гостям). Недействительная сессия = гость."""
    try:
        return get_current_user(request, db)
    except HTTPException:
        return None


def require_admin(user: User = Depends(get_current_user)) -> User:
    """Проверка роли выполняется на сервере: скрыть кнопку во фронтенде недостаточно."""
    if not user.is_admin:
        raise HTTPException(403, "Недостаточно прав")
    return user


# Те же проверки для async-эндпоинтов (чат, генерация описаний): сессия БД асинхронная.
async def get_current_user_async(request: Request, db: AsyncSession = Depends(get_async_db)) -> User:
    token = request.cookies.get(settings.session_cookie)
    if not token:
        raise HTTPException(401, "Требуется вход")

    session = await db.scalar(
        select(UserSession).where(
            UserSession.token_hash == hash_token(token),
            UserSession.expires_at > func.now(),
        )
    )
    if session is None:
        raise HTTPException(401, "Сессия недействительна или истекла")
    return session.user  # user загружен тем же запросом (lazy="joined"), ленивой подгрузки в async нет


async def require_admin_async(user: User = Depends(get_current_user_async)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "Недостаточно прав")
    return user
