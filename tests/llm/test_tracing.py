"""Маскирование персональных данных перед отправкой в LangSmith."""

import pytest

from app.llm.tracing import scrub


@pytest.mark.parametrize("raw,expected", [
    ("пишите на ivan.petrov+shop@example.com сегодня", "пишите на <email> сегодня"),
    ("карта 4242 4242 4242 4242 ок", "карта <card> ок"),
    ("карта 4242-4242-4242-4242", "карта <card>"),
    ("звоните +7 (900) 123-45-67", "звоните <phone>"),
    ("звоните 8 900 123 45 67", "звоните <phone>"),
])
def test_scrubs_personal_data(raw, expected):
    assert scrub(raw) == expected


@pytest.mark.parametrize("text", ["заказ 12345 от 2026-12-22", "кружка за 12.50 USD", "ничего личного", "id 1234567"])
def test_does_not_touch_harmless_numbers(text):
    assert scrub(text) == text
