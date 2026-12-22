"""Клиент Stripe: защита от боевого ключа и параметры создаваемой сессии."""

from types import SimpleNamespace

import pytest
import stripe

from app.core.config import settings
from app.integrations.stripe import client as stripe_client
from tests.fakes.auth import make_user
from tests.fakes.orders import get_order, make_order


@pytest.mark.parametrize("key", ["", "sk_live_abc", "sk_test_replace_me", "rk_live_x", "garbage"])
def test_refuses_non_test_or_placeholder_key(monkeypatch, key):
    monkeypatch.setattr(settings, "stripe_secret_key", key)
    with pytest.raises(stripe_client.StripeNotConfigured):
        stripe_client.get_client()


@pytest.mark.parametrize("key", ["sk_test_abc123", "rk_test_abc123"])
def test_accepts_test_key(monkeypatch, key):
    monkeypatch.setattr(settings, "stripe_secret_key", key)
    assert isinstance(stripe_client.get_client(), stripe.StripeClient)


def test_create_checkout_session_params(monkeypatch):
    captured = {}

    class FakeSessions:
        def create(self, params, options):
            captured.update(params=params, options=options)
            return SimpleNamespace(id="cs_test_new", url="https://stripe.test/pay")

    fake = SimpleNamespace(v1=SimpleNamespace(checkout=SimpleNamespace(sessions=FakeSessions())))
    monkeypatch.setattr(stripe_client, "get_client", lambda: fake)
    monkeypatch.setattr(settings, "base_url", "http://shop.test")
    uid, _ = make_user()
    order = get_order(make_order(uid, qty=3, session_id=None))
    session = stripe_client.create_checkout_session(order, "buyer@example.com")
    p = captured["params"]
    assert session.id == "cs_test_new"
    assert p["mode"] == "payment" and p["customer_email"] == "buyer@example.com"
    assert p["client_reference_id"] == str(order.id) and p["metadata"] == {"order_id": str(order.id)}
    assert p["line_items"][0]["quantity"] == 3
    assert p["line_items"][0]["price_data"]["unit_amount"] == order.items[0].unit_price_cents
    assert p["success_url"] == "http://shop.test/success?session_id={CHECKOUT_SESSION_ID}"
    assert captured["options"]["idempotency_key"].startswith(f"order-{order.id}-") and captured["options"]["idempotency_key"].endswith("-first")
