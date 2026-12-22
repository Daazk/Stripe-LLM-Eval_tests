"""Состояние чата: «ход идёт» и готовые ответы. Память процесса и Redis (подменённый), ключи Redis неизменны."""

import asyncio
import json
import uuid

import pytest
import redis

from app.chat import state
from app.core import redis_state
from app.schemas import ChatOut


def out(text="ответ"):
    return ChatOut(conversation_id=1, reply=text)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clean_local():
    state._active_local.clear()
    state._replies_local.clear()
    yield


# --- Без Redis ------------------------------------------------------------------------------------

def test_one_turn_at_a_time_per_user_locally():
    assert run(state.acquire_turn(1)) == state.LOCAL_TOKEN
    assert run(state.acquire_turn(1)) is None
    assert run(state.acquire_turn(2)) == state.LOCAL_TOKEN  # другой пользователь не мешает
    run(state.release_turn(1, state.LOCAL_TOKEN))
    assert run(state.acquire_turn(1)) == state.LOCAL_TOKEN


def test_release_none_is_noop():
    run(state.release_turn(1, None))


def test_reply_roundtrip_locally():
    rid = uuid.uuid4()
    assert run(state.get_reply(1, rid)) is None
    run(state.put_reply(1, rid, "привет", out()))
    message, reply = run(state.get_reply(1, rid))
    assert message == "привет" and reply.reply == "ответ"
    assert run(state.get_reply(2, rid)) is None  # ответ принадлежит пользователю


def test_local_reply_expires(monkeypatch):
    monkeypatch.setattr(state, "REPLY_TTL", -1)
    rid = uuid.uuid4()
    run(state.put_reply(1, rid, "привет", out()))
    assert run(state.get_reply(1, rid)) is None


def test_local_reply_store_is_bounded(monkeypatch):
    monkeypatch.setattr(state, "_LOCAL_REPLY_MAX", 3)
    ids = [uuid.uuid4() for _ in range(5)]
    for i in ids:
        run(state.put_reply(1, i, "m", out()))
    assert len(state._replies_local) == 3
    assert run(state.get_reply(1, ids[0])) is None and run(state.get_reply(1, ids[-1])) is not None


# --- С Redis (подмена) ------------------------------------------------------------------------------

class FakeRedis:
    def __init__(self):
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int] = {}
        self.broken = False

    async def set(self, key, value, nx=False, ex=None):
        if self.broken:
            raise redis.ConnectionError("down")
        if nx and key in self.data:
            return None
        self.data[key], self.ttl[key] = value, ex
        return True

    async def get(self, key):
        if self.broken:
            raise redis.ConnectionError("down")
        return self.data.get(key)

    async def eval(self, script, numkeys, key, token):
        if self.data.get(key) == token:
            del self.data[key]
            return 1
        return 0


@pytest.fixture
def fake_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(redis_state, "enabled", lambda: True)
    monkeypatch.setattr(redis_state, "async_client", lambda: fake)
    monkeypatch.setattr(redis_state, "mark_down", lambda e: None)
    return fake


def test_redis_turn_marker_key_and_ttl(fake_redis):
    token = run(state.acquire_turn(7))
    assert token and token != state.LOCAL_TOKEN
    assert "chat:turn:7" in fake_redis.data  # формат ключа не менялся при рефакторинге
    assert fake_redis.ttl["chat:turn:7"] == state._turn_ttl()
    assert run(state.acquire_turn(7)) is None


def test_redis_release_only_by_owner(fake_redis):
    token = run(state.acquire_turn(7))
    run(state.release_turn(7, "чужой-токен"))
    assert "chat:turn:7" in fake_redis.data
    run(state.release_turn(7, token))
    assert "chat:turn:7" not in fake_redis.data


def test_redis_reply_key_payload_and_ttl(fake_redis):
    rid = uuid.uuid4()
    run(state.put_reply(3, rid, "привет", out("Здравствуйте")))
    key = f"chat:reply:3:{rid}"
    assert key in fake_redis.data and fake_redis.ttl[key] == 600
    assert json.loads(fake_redis.data[key])["message"] == "привет"
    message, reply = run(state.get_reply(3, rid))
    assert message == "привет" and reply.reply == "Здравствуйте"


def test_redis_failure_falls_back_to_memory(fake_redis):
    fake_redis.broken = True
    assert run(state.acquire_turn(9)) == state.LOCAL_TOKEN  # чат продолжает работать без Redis
    rid = uuid.uuid4()
    run(state.put_reply(9, rid, "m", out()))
    assert run(state.get_reply(9, rid)) is not None
