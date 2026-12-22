"""Лимитер «скользящее окно»: режим без Redis (память процесса) и формат ключей Redis."""

import hashlib

import pytest

from app.services import ratelimit
from app.services.ratelimit import SlidingWindowLimiter


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: now[0])
    return now


def limiter(limit=3, window=60):
    return SlidingWindowLimiter("t", limit=limit, window_seconds=window)


def test_allows_up_to_limit_then_blocks(clock):
    lim = limiter()
    assert [lim.hit("a") for _ in range(4)] == [True, True, True, False]
    assert lim.is_blocked("a") and not lim.is_blocked("b")  # ключи независимы


def test_rejected_hits_are_not_counted(clock):
    lim = limiter(limit=1)
    assert lim.hit("a") and not lim.hit("a") and not lim.hit("a")
    clock[0] += 61
    assert lim.hit("a")  # окно прошло: одна учтённая попытка истекла, лишние не копились


def test_window_slides(clock):
    lim = limiter(limit=2, window=60)
    lim.hit("a"); clock[0] += 30; lim.hit("a")
    assert not lim.hit("a")
    clock[0] += 31  # первая попытка вышла из окна, вторая ещё внутри
    assert lim.hit("a") and not lim.hit("a")


def test_retry_after_counts_down(clock):
    lim = limiter(limit=1, window=60)
    assert lim.retry_after("a") == 0
    lim.hit("a")
    assert lim.retry_after("a") == 61  # округление вверх: на миллисекунду позже, чем «ровно 60 с»
    clock[0] += 45
    assert lim.retry_after("a") == 16


def test_add_counts_unconditionally_and_clear_resets(clock):
    lim = limiter(limit=2)
    lim.add("a"); lim.add("a"); lim.add("a")  # неудачные входы считаются всегда
    assert lim.is_blocked("a")
    lim.clear("a")
    assert not lim.is_blocked("a") and lim.hit("a")


def test_empty_keys_do_not_accumulate(clock):
    lim = limiter(limit=1, window=10)
    for i in range(50):
        lim.hit(f"k{i}")
    clock[0] += 11
    for i in range(50):
        lim.is_blocked(f"k{i}")
    assert len(lim._events) == 0


def test_async_interface_matches_sync(clock):
    import asyncio

    lim = limiter(limit=1)
    assert asyncio.run(lim.ahit("a")) is True and asyncio.run(lim.ahit("a")) is False


def test_redis_key_format_is_stable_and_hides_the_subject():
    """Ключи Redis при переносе модуля менять нельзя; email и IP лежат в хеше, не открытым текстом."""
    lim = SlidingWindowLimiter("login_email", limit=5, window_seconds=900)
    key = lim._key("victim@example.com")
    assert key == "rl:login_email:" + hashlib.sha256(b"victim@example.com").hexdigest()[:24]
    assert "victim" not in key
