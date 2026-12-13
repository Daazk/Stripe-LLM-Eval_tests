"""Подключение к Redis и «режим без Redis».

Redis хранит то, что должно быть общим для всех процессов приложения: счётчики лимитов, пометку «у пользователя
идёт ход» и готовые ответы для повторов (см. docs/redis.md). Здесь только подключение и защита от сбоев.

Правило надёжности: Redis вспомогательный, магазин без него должен работать. Если REDIS_URL не задан или Redis
не отвечает, код, который его использует, переходит на память процесса (как было раньше). После сбоя новые
обращения к Redis не делаются несколько секунд (COOLDOWN): иначе каждый запрос ждал бы таймаут.
"""

import logging
import time

import redis
import redis.asyncio as aredis

from app.core.config import settings

log = logging.getLogger("uvicorn.error")

# Ответ Redis должен прийти очень быстро (он в соседнем контейнере); дольше ждать нет смысла
SOCKET_TIMEOUT = 0.5
# Сколько секунд после сбоя не пробуем Redis снова
COOLDOWN = 5.0

_down_until = 0.0
_sync: redis.Redis | None = None
_async: aredis.Redis | None = None


def configured() -> bool:
    return bool(settings.redis_url)


def enabled() -> bool:
    """Можно ли сейчас обращаться к Redis (настроен и не в паузе после сбоя)."""
    return configured() and time.monotonic() >= _down_until


def mark_down(error: Exception) -> None:
    """Запоминает сбой: ближайшие COOLDOWN секунд работаем без Redis. В лог пишем только первый сбой серии."""
    global _down_until
    if time.monotonic() >= _down_until:
        log.warning("Redis недоступен (%s: %s), работаем на памяти процесса", type(error).__name__, error)
    _down_until = time.monotonic() + COOLDOWN


def sync_client() -> redis.Redis:
    global _sync
    if _sync is None:
        _sync = redis.Redis.from_url(
            settings.redis_url, decode_responses=True, health_check_interval=30,
            socket_timeout=SOCKET_TIMEOUT, socket_connect_timeout=SOCKET_TIMEOUT,
        )
    return _sync


def async_client() -> aredis.Redis:
    global _async
    if _async is None:
        _async = aredis.Redis.from_url(
            settings.redis_url, decode_responses=True, health_check_interval=30,
            socket_timeout=SOCKET_TIMEOUT, socket_connect_timeout=SOCKET_TIMEOUT,
        )
    return _async


def status() -> str:
    """off: Redis не настроен; ok: отвечает; down: настроен, но недоступен (работаем на памяти процесса)."""
    if not configured():
        return "off"
    try:
        sync_client().ping()
        return "ok"
    except redis.RedisError as e:
        mark_down(e)
        return "down"
