"""Трассировка в LangSmith с маскированием персональных данных.

Что попадает в трейсы: сообщения пользователей (свободный текст, в нём бывают email, телефоны, номера карт)
и результаты инструментов. Email и имена из профиля мы туда не передаём сознательно, но то, что человек
сам написал в чат, контролировать нельзя. Поэтому все строки в трейсах проходят через маскировщик
ДО отправки в LangSmith. Токены и ответы Anthropic API это не затрагивает: модель получает исходный текст.

Паттерны намеренно узкие: широкий «телефон» из цифр и дефисов съедал бы даты и id.
Это защита от случайной утечки, а не гарантия: имя или адрес, написанные словами, маскировщик не найдёт.
"""

import os
import re

from langsmith import Client
from langsmith.anonymizer import create_anonymizer

RULES = [
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "<email>"),
    # Номер карты: 13-19 цифр, пробелы и дефисы между группами допустимы
    (re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])"), "<card>"),
    # Телефон: с плюсом и кодом страны или российский 8 (9xx) xxx-xx-xx
    (re.compile(r"\+\d[\d\s().-]{8,}\d"), "<phone>"),
    (re.compile(r"(?<!\d)8[\s-]?\(?\d{3}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)"), "<phone>"),
]


def scrub(text: str) -> str:
    """Маскирует персональные данные в строке (используется и для комментариев к оценкам 👍/👎)."""
    for pattern, replacement in RULES:
        text = pattern.sub(replacement, text)
    return text


_anonymizer = create_anonymizer([{"pattern": pattern, "replace": replacement} for pattern, replacement in RULES])

# Клиент с маскировщиком. None, если трассировка выключена: тогда декораторы работают как обычно
client: Client | None = Client(anonymizer=_anonymizer) if os.getenv("LANGSMITH_TRACING", "").lower() == "true" else None
