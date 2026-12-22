"""Подключение к Redis и режим «без Redis»."""

import redis

from app.core import redis_state
from app.core.config import settings


def test_not_configured_means_off(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", "")
    assert not redis_state.configured() and not redis_state.enabled() and redis_state.status() == "off"


def test_failure_pauses_redis_then_resumes(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", "redis://localhost:6379/0")
    monkeypatch.setattr(redis_state, "_down_until", 0.0)
    clock = [100.0]
    monkeypatch.setattr(redis_state.time, "monotonic", lambda: clock[0])
    assert redis_state.enabled()
    redis_state.mark_down(redis.ConnectionError("x"))
    assert not redis_state.enabled()  # пауза после сбоя: запросы не ждут таймаут
    clock[0] += redis_state.COOLDOWN + 0.1
    assert redis_state.enabled()


def test_status_down_when_unreachable(monkeypatch):
    class Dead:
        def ping(self):
            raise redis.ConnectionError("нет связи")

    monkeypatch.setattr(settings, "redis_url", "redis://localhost:6379/0")
    monkeypatch.setattr(redis_state, "_down_until", 0.0)
    monkeypatch.setattr(redis_state, "sync_client", lambda: Dead())
    assert redis_state.status() == "down"
    monkeypatch.setattr(redis_state, "_down_until", 0.0)


def test_status_ok(monkeypatch):
    class Alive:
        def ping(self):
            return True

    monkeypatch.setattr(settings, "redis_url", "redis://localhost:6379/0")
    monkeypatch.setattr(redis_state, "sync_client", lambda: Alive())
    assert redis_state.status() == "ok"
