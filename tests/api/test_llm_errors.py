"""Перевод ошибок LLM в HTTP-статусы (общий для админки и чата)."""

import anthropic
import httpx2 as httpx
import pytest
from fastapi import HTTPException

from app.api.llm_errors import llm_http_errors
from app.llm.client import LLMBadOutput, LLMNotConfigured, LLMRefused, LLMTimeout

REQ = httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def resp(code):
    return httpx.Response(code, request=REQ)


@pytest.mark.parametrize("error,status", [
    (LLMNotConfigured("нет ключа"), 503),
    (LLMRefused("отказ"), 422),
    (LLMTimeout("долго"), 504),
    (LLMBadOutput("мусор"), 502),
    (anthropic.RateLimitError("rl", response=resp(429), body=None), 503),
    (anthropic.APITimeoutError(request=REQ), 504),
    (anthropic.AuthenticationError("bad key", response=resp(401), body=None), 503),
    (anthropic.InternalServerError("boom", response=resp(500), body=None), 502),
])
def test_error_mapping(error, status):
    with pytest.raises(HTTPException) as e:
        with llm_http_errors():
            raise error
    assert e.value.status_code == status


def test_internal_details_are_not_leaked():
    with pytest.raises(HTTPException) as e:
        with llm_http_errors():
            raise anthropic.InternalServerError("секретный внутренний текст", response=resp(500), body=None)
    assert "секретный" not in e.value.detail


def test_unrelated_exceptions_pass_through():
    with pytest.raises(KeyError):
        with llm_http_errors():
            raise KeyError("x")
