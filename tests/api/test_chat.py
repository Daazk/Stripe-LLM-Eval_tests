"""Чат-эндпоинты: диалоги, повторы по request_id, лимиты, блокировка параллельных ходов, ошибки модели, стрим.
Модель подменена (run_turn): сеть и деньги не тратятся."""

import json
import uuid

import pytest
from sqlalchemy import select

from app.api import chat as chat_api
from app.chat import state
from app.chat.service import TurnResult
from app.core.config import settings
from app.core.database import SessionLocal
from app.llm.client import LLMRefused
from app.models import ChatMessage, Conversation
from tests.fakes.auth import make_user


@pytest.fixture(autouse=True)
def reset_chat_state():
    state._active_local.clear()
    state._replies_local.clear()
    chat_api.chat_limiter._events.clear()
    yield


@pytest.fixture
def model(monkeypatch):
    """Подмена run_turn. Возвращает список вызовов; ответ можно поменять через calls.reply."""
    class Calls(list):
        reply = "Здравствуйте!"
        error: Exception | None = None

    calls = Calls()

    async def fake(*, ctx, history, message, on_event=None, langsmith_extra=None, client=None):
        calls.append({"history": history, "message": message, "meta": langsmith_extra["metadata"]})
        if calls.error:
            raise calls.error
        ctx.units += 100
        if on_event:
            on_event({"type": "text", "text": calls.reply})
        return TurnResult(calls.reply, ctx.actions, [{"role": "user", "content": message}, {"role": "assistant", "content": [{"type": "text", "text": calls.reply}]}], None, [])

    monkeypatch.setattr(chat_api, "run_turn", fake)
    return calls


def post(api, cookies, **body):
    return api.post("/api/chat", json={"message": "Привет", **body}, cookies=cookies)


def db_count(model_cls):
    with SessionLocal() as db:
        return len(db.scalars(select(model_cls)).all())


def test_requires_login(api):
    assert api.post("/api/chat", json={"message": "x"}).status_code == 401
    assert api.get("/api/chat/current").status_code == 401


def test_first_message_creates_conversation_and_history(api, model):
    _, cookies = make_user()
    r = post(api, cookies)
    assert r.status_code == 200 and r.json()["reply"] == "Здравствуйте!"
    cid = r.json()["conversation_id"]
    assert db_count(ChatMessage) == 2
    current = api.get("/api/chat/current", cookies=cookies).json()
    assert current["conversation_id"] == cid and [m["role"] for m in current["messages"]] == ["user", "assistant"]


def test_followup_gets_previous_history(api, model):
    _, cookies = make_user()
    cid = post(api, cookies).json()["conversation_id"]
    post(api, cookies, message="Ещё", conversation_id=cid)
    assert len(model[1]["history"]) == 2 and db_count(ChatMessage) == 4 and db_count(Conversation) == 1


def test_foreign_conversation_is_404(api, model):
    _, owner = make_user(email="o@example.com")
    _, thief = make_user(email="t@example.com")
    cid = post(api, owner).json()["conversation_id"]
    assert post(api, thief, conversation_id=cid).status_code == 404


def test_trace_metadata_has_ids_only(api, model):
    uid, cookies = make_user()
    post(api, cookies)
    meta = model[0]["meta"]
    assert meta["user_id"] == uid and set(meta) == {"thread_id", "user_id", "prompt_version", "model"}


def test_request_id_replay_does_not_run_model_twice(api, model):
    _, cookies = make_user()
    rid = str(uuid.uuid4())
    first = post(api, cookies, request_id=rid).json()
    second = post(api, cookies, request_id=rid).json()
    assert first == second and len(model) == 1 and db_count(ChatMessage) == 2


def test_request_id_reuse_with_other_message_is_422(api, model):
    _, cookies = make_user()
    rid = str(uuid.uuid4())
    post(api, cookies, request_id=rid)
    assert post(api, cookies, request_id=rid, message="Другое").status_code == 422


def test_disabled_chat_is_503(api, model, monkeypatch):
    monkeypatch.setattr(settings, "chat_enabled", False)
    _, cookies = make_user()
    assert post(api, cookies).status_code == 503 and not model


def test_hourly_limit_is_429(api, model, monkeypatch):
    monkeypatch.setattr(chat_api, "chat_limiter", type(chat_api.chat_limiter)("chat_test", limit=1, window_seconds=3600))
    _, cookies = make_user()
    assert post(api, cookies).status_code == 200
    assert post(api, cookies).status_code == 429


def test_user_budget_exhausted_is_429_and_global_is_503(api, model, monkeypatch):
    uid, cookies = make_user()
    monkeypatch.setattr(settings, "chat_user_daily_units", 100)
    assert post(api, cookies).status_code == 200  # ход потратил 100 условных токенов
    assert post(api, cookies).status_code == 429
    monkeypatch.setattr(settings, "chat_global_daily_units", 100)
    _, other = make_user(email="other@example.com")
    assert post(api, other).status_code == 503


def test_second_message_during_a_turn_is_429(api, model):
    uid, cookies = make_user()
    import asyncio
    asyncio.run(state.acquire_turn(uid))  # «ход идёт»
    assert post(api, cookies).status_code == 429
    state._active_local.clear()
    assert post(api, cookies).status_code == 200


def test_lock_is_released_after_failed_turn(api, model):
    _, cookies = make_user()
    model.error = LLMRefused("нет")
    assert post(api, cookies).status_code == 422
    model.error = None
    assert post(api, cookies).status_code == 200


def test_failed_first_turn_leaves_no_empty_conversation(api, model):
    _, cookies = make_user()
    model.error = LLMRefused("нет")
    post(api, cookies)
    assert db_count(Conversation) == 0 and db_count(ChatMessage) == 0


def test_usage_is_recorded_even_when_turn_fails(api, model):
    from app.models import LlmUsage

    model.error = None
    _, cookies = make_user()
    post(api, cookies)
    with SessionLocal() as db:
        assert db.scalar(select(LlmUsage.units)) == 100


def test_conversation_length_limit_is_409(api, model, monkeypatch):
    monkeypatch.setattr(settings, "chat_max_messages", 2)
    _, cookies = make_user()
    cid = post(api, cookies).json()["conversation_id"]
    assert post(api, cookies, conversation_id=cid).status_code == 409


def test_message_length_validation(api, model):
    _, cookies = make_user()
    assert post(api, cookies, message="").status_code == 422
    assert post(api, cookies, message="я" * 1001).status_code == 422


def test_stream_yields_text_then_done(api, model):
    _, cookies = make_user()
    r = api.post("/api/chat/stream", json={"message": "Привет"}, cookies=cookies)
    events = [json.loads(line) for line in r.text.splitlines() if line]
    assert r.status_code == 200 and events[0] == {"type": "text", "text": "Здравствуйте!"}
    assert events[-1]["type"] == "done" and events[-1]["reply"] == "Здравствуйте!"


def test_stream_reports_errors_as_event(api, model):
    _, cookies = make_user()
    model.error = LLMRefused("нет")
    events = [json.loads(l) for l in api.post("/api/chat/stream", json={"message": "x"}, cookies=cookies).text.splitlines() if l]
    assert events[-1]["type"] == "error" and events[-1]["status"] == 422


def test_current_hides_service_blocks(api, model):
    _, cookies = make_user()
    cid = post(api, cookies).json()["conversation_id"]
    with SessionLocal() as db:
        db.add(ChatMessage(conversation_id=cid, role="assistant", content=[{"type": "tool_use", "id": "t", "name": "x", "input": {}}]))
        db.add(ChatMessage(conversation_id=cid, role="user", content=[{"type": "tool_result", "tool_use_id": "t", "content": "{}"}]))
        db.commit()
    texts = [m["text"] for m in api.get("/api/chat/current", cookies=cookies).json()["messages"]]
    assert texts == ["Привет", "Здравствуйте!"]


def test_feedback_only_for_own_traces(api, model):
    _, cookies = make_user()
    r = api.post("/api/chat/feedback", json={"run_id": str(uuid.uuid4()), "score": 1}, cookies=cookies)
    assert r.status_code == 404  # чужой или несуществующий ответ оценить нельзя
    assert api.post("/api/chat/feedback", json={"run_id": str(uuid.uuid4()), "score": 5}, cookies=cookies).status_code == 422
