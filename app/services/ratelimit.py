"""Лимитер «скользящее окно»: не больше N обращений за окно времени.

Где хранятся счётчики:
  * Redis (если задан REDIS_URL): счётчики общие для всех процессов и переживают перезапуск приложения.
    Каждое обращение это запись в отсортированном множестве (sorted set), время берёт сам Redis (TIME),
    а проверка и запись выполняются одним Lua-скриптом, поэтому две копии приложения не обгонят друг друга;
  * память процесса: запасной вариант, если Redis не настроен или не отвечает. Лимит тогда действует
    в каждом процессе отдельно, но защита не отключается.
"""

import hashlib
import os
import time
from collections import defaultdict, deque
from threading import Lock

import redis

from app.core import redis_state

# Все скрипты: удалить записи старше окна, затем действовать. Время берём у Redis, а не у приложения.
_PRUNE = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local window = tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
"""

# Учесть обращение, если лимит не исчерпан. 1 = учтено, 0 = лимит исчерпан
_HIT = _PRUNE + """
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then return 0 end
redis.call('ZADD', KEYS[1], now, now .. ':' .. ARGV[3])
redis.call('PEXPIRE', KEYS[1], window)
return 1
"""

# Учесть обращение безусловно (например, неудачный вход)
_ADD = _PRUNE + """
redis.call('ZADD', KEYS[1], now, now .. ':' .. ARGV[3])
redis.call('PEXPIRE', KEYS[1], window)
return 1
"""

# Сколько миллисекунд ждать до освобождения (0 = лимит не исчерпан)
_WAIT = _PRUNE + """
if redis.call('ZCARD', KEYS[1]) < tonumber(ARGV[1]) then return 0 end
local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
return math.max(1, tonumber(oldest[2]) + window - now)
"""


class SlidingWindowLimiter:
    def __init__(self, name: str, limit: int, window_seconds: int):
        self.name = name  # префикс ключей в Redis: у каждого лимитера свой
        self.limit = limit
        self.window = window_seconds
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()
        self._scripts: dict[tuple[str, bool], object] = {}

    # --- Redis -----------------------------------------------------------------------------------

    def _key(self, key: str) -> str:
        # В Redis кладём хеш: email и IP-адреса не должны лежать там открытым текстом
        return f"rl:{self.name}:{hashlib.sha256(key.encode()).hexdigest()[:24]}"

    def _args(self) -> list:
        return [self.limit, self.window * 1000, os.urandom(4).hex()]

    def _script(self, kind: str, source: str, is_async: bool):
        cache_key = (kind, is_async)
        if cache_key not in self._scripts:
            client = redis_state.async_client() if is_async else redis_state.sync_client()
            self._scripts[cache_key] = client.register_script(source)
        return self._scripts[cache_key]

    def _redis_call(self, kind: str, source: str, key: str):
        """Результат скрипта или None, если Redis недоступен (тогда вызывающий идёт в память)."""
        if not redis_state.enabled():
            return None
        try:
            return self._script(kind, source, False)(keys=[self._key(key)], args=self._args())
        except redis.RedisError as e:
            redis_state.mark_down(e)
            return None

    async def _redis_acall(self, kind: str, source: str, key: str):
        if not redis_state.enabled():
            return None
        try:
            return await self._script(kind, source, True)(keys=[self._key(key)], args=self._args())
        except redis.RedisError as e:
            redis_state.mark_down(e)
            return None

    # --- Память процесса (запасной вариант) --------------------------------------------------------

    def _prune(self, key: str, now: float) -> deque[float]:
        events = self._events[key]
        while events and events[0] <= now - self.window:
            events.popleft()
        if not events:
            self._events.pop(key, None)  # не копим пустые ключи
        return events

    def _local_hit(self, key: str) -> bool:
        with self._lock:
            now = time.monotonic()
            if len(self._prune(key, now)) >= self.limit:
                return False
            self._events[key].append(now)
            return True

    # --- Публичный интерфейс ------------------------------------------------------------------------

    def hit(self, key: str) -> bool:
        """Учесть обращение. False, если лимит уже исчерпан (обращение тогда не учитывается)."""
        result = self._redis_call("hit", _HIT, key)
        return self._local_hit(key) if result is None else bool(result)

    async def ahit(self, key: str) -> bool:
        """То же для async-кода (чат, админка): не блокирует event loop на время обращения к Redis."""
        result = await self._redis_acall("hit", _HIT, key)
        return self._local_hit(key) if result is None else bool(result)

    def _wait_ms(self, key: str) -> int:
        result = self._redis_call("wait", _WAIT, key)
        if result is not None:
            return int(result)
        with self._lock:
            now = time.monotonic()
            events = self._prune(key, now)
            if len(events) < self.limit:
                return 0
            return int((events[0] + self.window - now) * 1000) + 1

    def is_blocked(self, key: str) -> bool:
        return self._wait_ms(key) > 0

    def retry_after(self, key: str) -> int:
        """Через сколько секунд можно повторить (0, если уже можно)."""
        ms = self._wait_ms(key)
        return 0 if ms <= 0 else max(1, -(-ms // 1000))

    def add(self, key: str) -> None:
        if self._redis_call("add", _ADD, key) is None:
            with self._lock:
                now = time.monotonic()
                self._prune(key, now)
                self._events[key].append(now)

    def clear(self, key: str) -> None:
        if redis_state.enabled():
            try:
                redis_state.sync_client().delete(self._key(key))
            except redis.RedisError as e:
                redis_state.mark_down(e)
        with self._lock:
            self._events.pop(key, None)
