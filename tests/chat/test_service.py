"""Цикл хода ассистента: история для модели, защита ответа, ограничения. Модель подменена сценарием."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.chat import service as chat
from app.core.config import settings
from app.llm.client import LLMBadOutput, LLMRefused, LLMTimeout
from app.llm.tools import ToolContext
from app.models import Product
from tests.fakes.asyncdb import run_async

# --- Вспомогательное: вид истории -----------------------------------------------------------------


def test_compact_history_drops_thinking_and_folds_tool_results():
    big = json.dumps({"products": [{"id": 1, "name": "Кружка", "price": "12.50 USD", "description": "я" * 400, "specs": "x"}], "available_categories": ["А"]})
    history = [
        {"role": "user", "content": "найди кружку"},
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "..."}, {"type": "tool_use", "id": "t1", "name": "search_products", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": big}]},
        {"role": "assistant", "content": [{"type": "text", "text": "Вот кружка за 12.50 USD"}]},
    ]
    out = chat.compact_history(history)
    assert out[0] == history[0] and out[3] == history[3]
    assert [b["type"] for b in out[1]["content"]] == ["tool_use"]  # thinking убран, пара tool_use/tool_result сохранена
    folded = json.loads(out[2]["content"][0]["content"])
    assert folded["products"][0]["id"] == 1 and folded["products"][0]["price"] == "12.50 USD"
    assert len(folded["products"][0]["description"]) == chat.DESCRIPTION_KEEP and "available_categories" not in folded
    assert history[2]["content"][0]["content"] == big  # исходная история не изменена


def test_compact_is_deterministic_for_cache():
    h = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": '{"orders":[{"order_id":1,"total":"5.00 USD","status":"paid","items":[]}]}'}]}]
    assert chat.compact_history(h) == chat.compact_history(h)


@pytest.mark.parametrize("content", ["не json", "[1,2]", "null", '{"unknown": 1}'])
def test_unparseable_tool_result_gets_stale_note(content):
    assert chat._compact_result(content) == chat.STALE_RESULT


def test_cache_breakpoint_on_copy_only():
    msgs = [{"role": "user", "content": "привет"}]
    marked = chat.with_cache_breakpoint(msgs)
    assert marked[-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert msgs == [{"role": "user", "content": "привет"}]


def test_context_texts_collects_user_and_assistant_text():
    h = [{"role": "user", "content": "q"}, {"role": "assistant", "content": [{"type": "text", "text": "a"}, {"type": "tool_use", "id": "x"}]}]
    assert chat._context_texts(h) == ["q", "a"]


def test_prompt_version_tracks_prompt_and_tools_not_paths():
    assert chat.PROMPT_VERSION.startswith(chat.PROMPT_LABEL + "-") and len(chat.PROMPT_VERSION.split("-")[-1]) == 6
    assert chat.SYSTEM_BLOCKS[0]["cache_control"] == {"type": "ephemeral"}


# --- Ход целиком -----------------------------------------------------------------------------------

class Block(SimpleNamespace):
    def model_dump(self, mode=None, exclude_none=False):
        return {k: v for k, v in vars(self).items() if not (exclude_none and v is None)}


def text(t):
    return Block(type="text", text=t)


def tool_use(name, args, id="tu_1"):
    return Block(type="tool_use", id=id, name=name, input=args)


def message(blocks, stop="end_turn"):
    usage = SimpleNamespace(input_tokens=100, output_tokens=10, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    return SimpleNamespace(content=blocks, stop_reason=stop, usage=usage)


class ScriptedClient:
    """Отдаёт заранее заданные ответы по очереди и запоминает запросы."""

    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []
        self.messages = self

    @asynccontextmanager
    async def stream(self, **kwargs):
        self.requests.append(kwargs)
        response = self.responses.pop(0)

        async def chunks():
            for b in response.content:
                if b.type == "text":
                    yield b.text

        yield SimpleNamespace(text_stream=chunks(), get_final_message=lambda: _done(response))


async def _done(value):
    return value


def turn(client, msg="Покажи кружку", history=None, on_event=None):
    async def go(db):
        ctx = ToolContext(db=db, user_id=0)
        result = await chat.run_turn(ctx=ctx, history=history or [], message=msg, on_event=on_event, client=client)
        return result, ctx

    return run_async(go)


def product():
    async def go(db):
        return await db.scalar(select(Product).where(Product.is_active).order_by(Product.id))
    return run_async(go)


def test_simple_answer():
    events = []
    result, ctx = turn(ScriptedClient(message([text("Привет! Чем помочь?")])), on_event=events.append)
    assert result.reply == "Привет! Чем помочь?" and result.guard == []
    assert [m["role"] for m in result.new_messages] == ["user", "assistant"]
    assert events == [{"type": "text", "text": "Привет! Чем помочь?"}]
    assert ctx.units == 100 + 10 * 5


def test_tool_call_then_answer_uses_database_price():
    p = product()
    price = f"{p.price_cents / 100:.2f}"
    client = ScriptedClient(
        message([text("Секунду"), tool_use("get_product", {"product_id": p.id})], stop="tool_use"),
        message([text(f"{p.name} стоит {price} USD")]),
    )
    events = []
    result, ctx = turn(client, on_event=events.append)
    assert result.guard == [] and price in result.reply
    assert [m["role"] for m in result.new_messages] == ["user", "assistant", "user", "assistant"]
    assert result.new_messages[2]["content"][0]["type"] == "tool_result"
    assert {"type": "reset"} in events and {"type": "status", "tool": "get_product"} in events
    assert ctx.units == 2 * 150


def test_invented_price_triggers_one_retry_and_bad_text_is_not_stored():
    client = ScriptedClient(message([text("Кружка стоит 1.11 USD")]), message([text("Уточните, какую кружку вы ищете")]))
    result, _ = turn(client)
    assert result.guard == ["prices"] and "1.11" not in json.dumps(result.new_messages, ensure_ascii=False)
    assert "Проверка сервера" in json.dumps(client.requests[1]["messages"], ensure_ascii=False)  # модель видит замечание


def test_price_invented_twice_is_replaced_by_fallback():
    client = ScriptedClient(message([text("Кружка 1.11 USD")]), message([text("Кружка 2.22 USD")]))
    result, _ = turn(client)
    assert result.reply == chat.PRICE_FALLBACK and result.guard == ["prices", "prices_fallback"]
    assert result.new_messages[-1]["content"][0]["text"] == chat.PRICE_FALLBACK  # в историю идёт то, что увидел пользователь


def test_foreign_links_are_stripped(monkeypatch):
    monkeypatch.setattr(settings, "base_url", "http://shop.test")
    result, _ = turn(ScriptedClient(message([text("Оплатите на http://evil.example/pay")])))
    assert "evil" not in result.reply and result.guard == ["links"]


def test_refusal_and_truncation_and_empty_reply():
    with pytest.raises(LLMRefused):
        turn(ScriptedClient(message([], stop="refusal")))
    with pytest.raises(LLMBadOutput, match="обрезан"):
        turn(ScriptedClient(message([text("...")], stop="max_tokens")))
    with pytest.raises(LLMBadOutput, match="Пустой"):
        turn(ScriptedClient(message([text("   ")])))


def test_endless_tool_loop_is_stopped(monkeypatch):
    monkeypatch.setattr(settings, "chat_max_steps", 3)
    loop = [message([tool_use("search_products", {"limit": 1})], stop="tool_use") for _ in range(3)]
    with pytest.raises(LLMBadOutput, match="число шагов"):
        turn(ScriptedClient(*loop))


def test_turn_deadline(monkeypatch):
    monkeypatch.setattr(settings, "chat_turn_timeout_seconds", 0)
    with pytest.raises(LLMTimeout):
        turn(ScriptedClient(message([text("поздно")])))


def test_history_is_compacted_before_sending():
    big = {"type": "tool_result", "tool_use_id": "t", "content": json.dumps({"products": [{"id": 1, "name": "К", "price": "1.00 USD", "description": "я" * 400}]})}
    history = [{"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "search_products", "input": {}}]}, {"role": "user", "content": [big]}]
    client = ScriptedClient(message([text("ок")]))
    turn(client, history=history)
    sent = client.requests[0]["messages"]
    assert len(sent[1]["content"][0]["content"]) < len(big["content"])
    assert client.requests[0]["tools"] == chat.TOOLS and client.requests[0]["system"] == chat.SYSTEM_BLOCKS
