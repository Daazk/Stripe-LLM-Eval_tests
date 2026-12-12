"""Криптографические примитивы: пароли и токены сессий."""

import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

# argon2id с параметрами по умолчанию (рекомендации OWASP): намеренно медленный и жадный до памяти,
# поэтому перебирать украденные хэши дорого. В отличие от sha256/md5 соль и параметры
# уже зашиты в саму строку хэша.
_hasher = PasswordHasher()

# Хэш "пустышка": проверяем против него, когда email не найден. Тогда ответ приходит за то же время,
# и по задержке нельзя узнать, зарегистрирован ли email (timing attack).
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored_hash: str | None, password: str) -> bool:
    """True, если пароль подходит. Для несуществующего пользователя stored_hash=None."""
    try:
        return _hasher.verify(stored_hash or _DUMMY_HASH, password) and stored_hash is not None
    except (VerifyMismatchError, InvalidHashError):
        return False


def password_needs_rehash(stored_hash: str) -> bool:
    """Если параметры argon2 усилили, хэш обновим при ближайшем входе."""
    return _hasher.check_needs_rehash(stored_hash)


def new_session_token() -> str:
    # 256 бит случайности из системного генератора: угадать невозможно
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    # Для токена с высокой энтропией достаточно быстрого SHA-256 (медленный argon2 нужен паролям)
    return hashlib.sha256(token.encode()).hexdigest()
