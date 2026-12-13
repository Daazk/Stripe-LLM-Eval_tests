"""Перевод ошибок LLM в понятные HTTP-ответы (общий для админки и чата)."""

import logging
from contextlib import contextmanager

import anthropic
from fastapi import HTTPException

from app.services.llm import LLMBadOutput, LLMNotConfigured, LLMRefused, LLMTimeout

log = logging.getLogger("uvicorn.error")


@contextmanager
def llm_http_errors():
    try:
        yield
    except LLMNotConfigured as e:
        raise HTTPException(503, str(e))
    except LLMRefused as e:
        raise HTTPException(422, str(e))
    except LLMTimeout:
        raise HTTPException(504, "Ассистент не успел ответить, попробуйте ещё раз")
    except LLMBadOutput as e:
        log.error("LLM: %s", e)
        raise HTTPException(502, "Модель вернула некорректный ответ, попробуйте ещё раз")
    except anthropic.RateLimitError:
        raise HTTPException(503, "Сервис LLM перегружен, попробуйте позже")
    except anthropic.APITimeoutError:
        raise HTTPException(504, "Ассистент не успел ответить, попробуйте ещё раз")
    except anthropic.AuthenticationError:
        log.error("Anthropic отклонил ключ: проверьте ANTHROPIC_API_KEY")
        raise HTTPException(503, "LLM не настроен: ключ отклонён")
    except anthropic.APIError as e:
        # Подробности только в лог, клиенту общий текст
        log.error("Ошибка Anthropic API: %s", e)
        raise HTTPException(502, "Ошибка сервиса LLM, подробности в логе сервера")
