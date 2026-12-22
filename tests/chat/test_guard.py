"""Проверка ответа ассистента кодом: выдуманные цены и чужие ссылки."""

import pytest

from app.chat import guard
from app.core.config import settings


def test_prices_in_recognizes_currency_forms():
    assert guard.prices_in("Стоит 12.50 USD, а та за $7,5 и ещё 3 долларов") == [12.5, 7.5, 3.0]
    assert guard.prices_in("Артикул 12345, 20 штук") == []  # числа без валюты не цены


def test_allowed_prices_cover_tools_products_sums_and_user_numbers():
    allowed = guard.allowed_prices("у меня бюджет 30", ["цена 12.50 USD и 8.00 USD"], ["раньше называли 99 USD"])
    assert {12.5, 8.0, 99.0, 30.0} <= allowed
    assert {25.0, 20.5, 4.5} <= allowed  # 12.5×2, 12.5+8, 12.5−8


def test_ungrounded_prices_flags_invented_only():
    allowed = guard.allowed_prices("", ["Кружка 12.50 USD"])
    assert guard.ungrounded_prices("Кружка стоит 12.50 USD", allowed) == []
    assert guard.ungrounded_prices("Кружка стоит 9.99 USD", allowed) == [9.99]
    assert guard.ungrounded_prices("две кружки: 25 USD", allowed) == []


@pytest.mark.parametrize("url", ["http://shop.test/success", "https://shop.test", "https://cdn.shop.test/a.png"])
def test_own_links_are_kept(monkeypatch, url):
    monkeypatch.setattr(settings, "base_url", "http://shop.test")
    text, removed = guard.strip_foreign_links(f"см. {url} тут")
    assert url in text and removed == []


@pytest.mark.parametrize("url", ["http://evil.example/pay", "https://shop.test.evil.example/x", "www.evil.example", "https://notshop.test/"])
def test_foreign_links_are_removed(monkeypatch, url):
    monkeypatch.setattr(settings, "base_url", "http://shop.test")
    text, removed = guard.strip_foreign_links(f"оплатите тут {url} срочно")
    assert url not in text and guard.REMOVED_LINK in text and removed == [url]
