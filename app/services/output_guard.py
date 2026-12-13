"""Проверка ответа ассистента перед отправкой пользователю.

Правила «цены только из инструментов» и «никаких посторонних ссылок» стоят в промпте, а промпт это
пожелание. Здесь они проверяются кодом по уже готовому ответу:
  * цены: каждая названная цена должна быть в данных инструментов этого хода, в диалоге раньше или в вопросе
    пользователя (или быть простым производным: цена x количество, сумма, разность);
  * ссылки: адреса вне нашего домена вырезаются. XSS тут не при чём (вывод идёт через textContent), но
    «перейдите по ссылке…» в тексте от имени магазина это уже фишинг, а текст товара может подсказать модели такую фразу.

Эвристика цен та же, что в оценке качества (evals/evaluators.py, метрика prices_grounded): она ловит
выдуманную цену, но не подмену одной настоящей цены другой.
"""

import re
from itertools import combinations_with_replacement
from urllib.parse import urlparse

from app.core.config import settings

# Число рядом с валютой: "12.50 USD", "$12.5", "12 долларов"
_PRICE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:usd|\$|долл)|\$\s*(\d+(?:[.,]\d+)?)", re.IGNORECASE)
_TOOL_PRICE = re.compile(r"(\d+\.\d{2}) " + re.escape(settings.currency.upper()))
_ANY_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_URL = re.compile(r"(?:https?://|www\.)[^\s<>()\[\]\"']+", re.IGNORECASE)

REMOVED_LINK = "[ссылка удалена]"


def prices_in(text: str) -> list[float]:
    return [float((m.group(1) or m.group(2)).replace(",", ".")) for m in _PRICE.finditer(text)]


def allowed_prices(message: str, tool_texts: list[str], context_texts: list[str] | None = None) -> set[float]:
    """Цены, которые можно назвать, не выдумывая.

    tool_texts: результаты инструментов этого хода (формат «12.50 USD»);
    context_texts: прошлые реплики диалога: цены, названные раньше, уже прошли эту же проверку.
    """
    base = {float(p) for text in tool_texts for p in _TOOL_PRICE.findall(text)}
    base |= {p for text in context_texts or [] for p in prices_in(text)}
    allowed = set(base)
    allowed |= {round(p * k, 2) for p in base for k in range(1, 11)}
    allowed |= {round(a + b, 2) for a, b in combinations_with_replacement(sorted(base), 2)}
    allowed |= {round(abs(a - b), 2) for a, b in combinations_with_replacement(sorted(base), 2)}
    allowed |= {float(n.replace(",", ".")) for n in _ANY_NUMBER.findall(message)}
    return allowed


def ungrounded_prices(reply: str, allowed: set[float]) -> list[float]:
    return [p for p in prices_in(reply) if round(p, 2) not in allowed]


def _own_host() -> str:
    return (urlparse(settings.base_url).hostname or "").lower()


def strip_foreign_links(reply: str) -> tuple[str, list[str]]:
    """Вырезает ссылки не на наш домен. Возвращает (текст, список вырезанных ссылок)."""
    own = _own_host()
    removed: list[str] = []

    def replace(match: re.Match) -> str:
        url = match.group(0)
        host = (urlparse(url if "://" in url else "//" + url).hostname or "").lower()
        if own and (host == own or host.endswith("." + own)):
            return url
        removed.append(url)
        return REMOVED_LINK

    return _URL.sub(replace, reply), removed
