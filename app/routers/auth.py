"""Регистрация, вход, выход. Сессия хранится на сервере, в браузере только случайный токен в cookie."""

import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_user
from app.models import User, UserSession
from app.integrations.odoo import crm
from app.services.ratelimit import SlidingWindowLimiter
from app.schemas import UserOut
from app.core.security import (
    hash_password,
    hash_token,
    new_session_token,
    password_needs_rehash,
    verify_password,
)

log = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api/auth", tags=["auth"])

# 5 неудачных попыток на один email за 15 минут (защита аккаунта от подбора пароля)
# и 20 на один IP (защита от перебора многих аккаунтов с одного адреса).
failed_by_email = SlidingWindowLimiter("login_email", limit=5, window_seconds=15 * 60)
failed_by_ip = SlidingWindowLimiter("login_ip", limit=20, window_seconds=15 * 60)
# Регистрации с одного IP в час. Открытая регистрация без подтверждения email позволяет наделать много аккаунтов
# и обойти любые лимиты «на пользователя» (в том числе дневной бюджет чата).
# Если приложение стоит за прокси, request.client.host это адрес прокси: тогда нужен доверенный X-Forwarded-For.
register_by_ip = SlidingWindowLimiter("register_ip", limit=settings.register_per_ip_per_hour, window_seconds=3600)


class RegisterIn(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=100)
    # Минимум 10 символов (длина важнее "сложности"). Максимум нужен, чтобы нельзя было
    # прислать мегабайты и нагрузить argon2.
    password: str = Field(min_length=10, max_length=128)

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Имя не может быть пустым")
        return v


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


def _start_session(db: Session, user: User, response: Response) -> None:
    """Создаёт новую сессию и выставляет cookie. Токен при каждом входе новый."""
    # Заодно чистим истёкшие сессии этого пользователя
    db.execute(delete(UserSession).where(UserSession.user_id == user.id, UserSession.expires_at <= func.now()))

    ttl = timedelta(hours=settings.session_ttl_hours)
    token = new_session_token()
    db.add(UserSession(user_id=user.id, token_hash=hash_token(token), expires_at=datetime.now(timezone.utc) + ttl))
    db.commit()

    response.set_cookie(
        key=settings.session_cookie,
        value=token,
        max_age=int(ttl.total_seconds()),
        httponly=True,  # JavaScript страницы не видит cookie: XSS не украдёт сессию
        secure=settings.cookie_secure,  # только по HTTPS (включается, если BASE_URL=https://...)
        samesite="strict",  # браузер не шлёт cookie с чужих сайтов: защита от CSRF
        path="/",
    )


@router.post("/register", response_model=UserOut, status_code=201)
def register(
    data: RegisterIn, request: Request, response: Response, background: BackgroundTasks, db: Session = Depends(get_db)
):
    ip = request.client.host if request.client else "unknown"
    if not register_by_ip.hit(ip):
        raise HTTPException(
            429, "Слишком много регистраций с вашего адреса, попробуйте позже",
            headers={"Retry-After": str(register_by_ip.retry_after(ip))},
        )
    email = data.email.lower()
    user = User(email=email, name=data.name, password_hash=hash_password(data.password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        # Уникальный индекс по email: срабатывает и при гонке двух одновременных регистраций.
        # Компромисс: так видно, что email занят. Скрывать это пришлось бы подтверждением по почте.
        db.rollback()
        raise HTTPException(409, "Этот email уже зарегистрирован")

    _start_session(db, user, response)
    background.add_task(crm.sync_registration, user.email, user.name)
    return user


@router.post("/login", response_model=UserOut)
def login(data: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    email = data.email.lower()
    ip = request.client.host if request.client else "unknown"

    for limiter, key in ((failed_by_email, email), (failed_by_ip, ip)):
        if limiter.is_blocked(key):
            raise HTTPException(
                429, "Слишком много неудачных попыток, попробуйте позже",
                headers={"Retry-After": str(limiter.retry_after(key))},
            )

    user = db.scalar(select(User).where(User.email == email))
    # verify_password вызываем всегда, даже для несуществующего email: одинаковое время ответа
    if not verify_password(user.password_hash if user else None, data.password) or user is None:
        failed_by_email.add(email)
        failed_by_ip.add(ip)
        # Одно и то же сообщение для "нет такого email" и "неверный пароль"
        raise HTTPException(401, "Неверный email или пароль")

    failed_by_email.clear(email)
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(data.password)

    _start_session(db, user, response)
    return user


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    """Удаляет сессию на сервере, а не только cookie: украденный токен после выхода перестаёт работать."""
    token = request.cookies.get(settings.session_cookie)
    if token:
        db.execute(delete(UserSession).where(UserSession.token_hash == hash_token(token)))
        db.commit()
    response.delete_cookie(settings.session_cookie, path="/")
    response.status_code = 204
    return response


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user
