"""Настройки: имена переменных окружения и производные значения."""

import pytest

from app.core.config import Settings, settings


@pytest.mark.parametrize("url,secure", [("https://shop.example", True), ("http://localhost:8000", False)])
def test_cookie_secure_follows_base_url(monkeypatch, url, secure):
    monkeypatch.setattr(settings, "base_url", url)
    assert settings.cookie_secure is secure


def test_env_variable_names_for_wholesale_and_odoo_are_stable():
    """Эти имена прописаны в .env, compose и документации: переименование сломает развёртывание."""
    expected = {"odoo_url", "odoo_db", "odoo_login", "odoo_admin_password", "redis_url", "celery_broker_url",
                "wholesale_min_total_quantity", "wholesale_max_attempts", "wholesale_autocreate_products",
                "stripe_secret_key", "stripe_webhook_secret", "database_url", "chat_enabled"}
    assert expected <= set(Settings.model_fields)


def test_environment_overrides_defaults(monkeypatch):
    monkeypatch.setenv("WHOLESALE_MIN_TOTAL_QUANTITY", "77")
    assert Settings().wholesale_min_total_quantity == 77
