"""Простой лимитер "скользящее окно" в памяти процесса.

Ограничение: счётчики живут в одном процессе и сбрасываются при перезапуске. Для учебного проекта этого
достаточно. Если запускать несколько воркеров или серверов, нужно хранить счётчики в Redis.
"""

import time
from collections import defaultdict, deque
from threading import Lock


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_seconds: int):
        self.limit = limit
        self.window = window_seconds
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        events = self._events[key]
        while events and events[0] <= now - self.window:
            events.popleft()
        if not events:
            self._events.pop(key, None)  # не копим пустые ключи
        return events

    def is_blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key, time.monotonic())) >= self.limit

    def retry_after(self, key: str) -> int:
        with self._lock:
            events = self._prune(key, time.monotonic())
            if len(events) < self.limit:
                return 0
            return max(1, int(events[0] + self.window - time.monotonic()) + 1)

    def add(self, key: str) -> None:
        with self._lock:
            now = time.monotonic()
            self._prune(key, now)
            self._events[key].append(now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def hit(self, key: str) -> bool:
        """Учесть обращение. False, если лимит уже исчерпан (обращение тогда не учитывается)."""
        with self._lock:
            now = time.monotonic()
            if len(self._prune(key, now)) >= self.limit:
                return False
            self._events[key].append(now)
            return True
