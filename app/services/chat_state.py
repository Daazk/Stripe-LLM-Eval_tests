"""Общее состояние чата: «у пользователя идёт ход» и готовые ответы для повторов (request_id).

Оба используются, чтобы не платить за один и тот же ход дважды. Хранилище:
  * Redis (если доступен): состояние общее для всех процессов приложения;
  * память процесса: запасной вариант (как было до Redis), если Redis не настроен или не отвечает.

Ключи в Redis:
  chat:turn:<user_id>            метка «ход идёт». SET NX + срок жизни: даже если процесс умрёт посреди хода,
                                 метка сама исчезнет, и человек не останется «занятым» навсегда;
  chat:reply:<user_id>:<req_id>  JSON {message, out}: готовый ответ на запрос с этим request_id, живёт 10 минут.
"""

import json
import logging
import os
import threading
import time

import redis

from app.core import redis_state
from app.core.config import settings
from app.schemas import ChatOut

log = logging.getLogger("uvicorn.error")

LOCAL_TOKEN = "local"
REPLY_TTL = 600  # секунд
_LOCAL_REPLY_MAX = 2000

_lock = threading.Lock()
_active_local: set[int] = set()
_replies_local: dict[tuple[int, str], tuple[float, str, ChatOut]] = {}

# Снять метку может только тот, кто её поставил (сравниваем токен): иначе ход, пережив срок жизни метки,
# мог бы снять метку уже другого хода.
_RELEASE = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) else return 0 end"


def _turn_ttl() -> int:
    # Чуть дольше максимальной длительности хода (после неё ход всё равно прерывается)
    return settings.chat_turn_timeout_seconds + 60


async def acquire_turn(user_id: int) -> str | None:
    """Токен, если ход начат, или None, если у пользователя уже идёт другой ход."""
    if redis_state.enabled():
        token = os.urandom(8).hex()
        try:
            if await redis_state.async_client().set(f"chat:turn:{user_id}", token, nx=True, ex=_turn_ttl()):
                return token
            return None
        except redis.RedisError as e:
            redis_state.mark_down(e)
    with _lock:
        if user_id in _active_local:
            return None
        _active_local.add(user_id)
        return LOCAL_TOKEN


async def release_turn(user_id: int, token: str | None) -> None:
    if token is None:
        return
    if token == LOCAL_TOKEN:
        with _lock:
            _active_local.discard(user_id)
        return
    try:
        await redis_state.async_client().eval(_RELEASE, 1, f"chat:turn:{user_id}", token)
    except redis.RedisError as e:
        redis_state.mark_down(e)  # метка исчезнет сама по сроку жизни


async def get_reply(user_id: int, request_id) -> tuple[str, ChatOut] | None:
    """(сообщение, ответ) для уже выполненного запроса с этим request_id, иначе None."""
    if redis_state.enabled():
        try:
            raw = await redis_state.async_client().get(f"chat:reply:{user_id}:{request_id}")
            if raw is not None:
                data = json.loads(raw)
                return data["message"], ChatOut.model_validate(data["out"])
        except redis.RedisError as e:
            redis_state.mark_down(e)
    with _lock:
        hit = _replies_local.get((user_id, str(request_id)))
    if hit is None or hit[0] < time.monotonic():
        return None
    return hit[1], hit[2]


async def put_reply(user_id: int, request_id, message: str, out: ChatOut) -> None:
    if redis_state.enabled():
        try:
            payload = json.dumps({"message": message, "out": out.model_dump(mode="json")}, ensure_ascii=False)
            await redis_state.async_client().set(f"chat:reply:{user_id}:{request_id}", payload, ex=REPLY_TTL)
            return
        except redis.RedisError as e:
            redis_state.mark_down(e)
    now = time.monotonic()
    with _lock:
        for key in [k for k, v in _replies_local.items() if v[0] < now]:
            del _replies_local[key]
        while len(_replies_local) >= _LOCAL_REPLY_MAX:  # самый старый уходит первым
            del _replies_local[next(iter(_replies_local))]
        _replies_local[(user_id, str(request_id))] = (now + REPLY_TTL, message, out)
