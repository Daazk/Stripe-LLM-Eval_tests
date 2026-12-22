"""Клиент модели: проверка настроек и разбор ответа при генерации описания. Сеть не используется."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.llm import client as llm


def response(text="", stop="end_turn"):
    return SimpleNamespace(stop_reason=stop, content=[SimpleNamespace(type="text", text=text)] if text else [],
                           usage=SimpleNamespace(input_tokens=10, output_tokens=20), _request_id="req_1")


def fake_client(resp):
    async def create(**kwargs):
        fake_client.kwargs = kwargs
        return resp
    return SimpleNamespace(messages=SimpleNamespace(create=create))


def draft(**over):
    d = {"description": "Удобная кружка для кофе.", "highlights": ["Керамика", "300 мл", "Можно в посудомойку"]}
    d.update(over)
    return json.dumps(d, ensure_ascii=False)


def generate(monkeypatch, resp):
    monkeypatch.setattr(llm, "get_client", lambda: fake_client(resp))
    return asyncio.run(llm.generate_description("Кружка", "старое", "кратко"))


@pytest.mark.parametrize("key", ["", "replace_me", "sk-ant-replace_me"])
def test_missing_or_placeholder_key(monkeypatch, key):
    monkeypatch.setattr(settings, "anthropic_api_key", key)
    with pytest.raises(llm.LLMNotConfigured):
        llm.make_client()


def test_user_message_wraps_data_in_tags_and_defaults_hints():
    msg = llm._user_message("Кружка", "старое", "")
    assert "<name>Кружка</name>" in msg and "<editor_hints>нет</editor_hints>" in msg


def test_successful_generation(monkeypatch):
    result = generate(monkeypatch, response(draft()))
    assert result.description.startswith("Удобная") and len(result.highlights) == 3
    kw = fake_client.kwargs
    assert kw["model"] == settings.llm_model and kw["system"] == llm.SYSTEM_PROMPT
    assert kw["output_config"]["format"]["type"] == "json_schema"


def test_refusal(monkeypatch):
    with pytest.raises(llm.LLMRefused):
        generate(monkeypatch, response(stop="refusal"))


def test_truncated_output(monkeypatch):
    with pytest.raises(llm.LLMBadOutput, match="обрезан"):
        generate(monkeypatch, response(draft(), stop="max_tokens"))


@pytest.mark.parametrize("text", ["не json", "{}", json.dumps({"description": "x"})])
def test_malformed_output(monkeypatch, text):
    with pytest.raises(llm.LLMBadOutput):
        generate(monkeypatch, response(text))


@pytest.mark.parametrize("over", [
    {"description": "я" * 601}, {"highlights": ["a", "b"]}, {"highlights": ["a", "b", "в" * 101]},
])
def test_length_limits_enforced_by_us(monkeypatch, over):
    with pytest.raises(llm.LLMBadOutput):
        generate(monkeypatch, response(draft(**over)))
