"""Оплата: «Купить сразу», повторная оплата заказа. Stripe подменён, сеть не нужна."""

from types import SimpleNamespace

import pytest
import stripe
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import SessionLocal
from app.integrations.stripe.client import StripeNotConfigured
from app.main import app
from app.models import Order, Product
from tests.fakes.auth import make_user
from tests.fakes.orders import get_order, make_order

client = TestClient(app)


@pytest.fixture
def stripe_ok(monkeypatch):
    calls = []

    def create(order, email):
        calls.append((order.id, email))
        return SimpleNamespace(id=f"cs_new_{len(calls)}", url="https://stripe.test/pay")

    monkeypatch.setattr("app.services.checkout.create_checkout_session", create)
    return calls


def product(n=0):
    with SessionLocal() as db:
        return list(db.scalars(select(Product).where(Product.is_active).order_by(Product.id).limit(n + 1)))[n]


def test_requires_login():
    assert client.post("/api/checkout", json={"product_id": 1, "quantity": 1}).status_code == 401


def test_buy_now_creates_pending_order_with_db_price(stripe_ok):
    _, cookies = make_user()
    p = product()
    # цену пытаются подсунуть: поле игнорируется
    r = client.post("/api/checkout", json={"product_id": p.id, "quantity": 3, "price_cents": 1}, cookies=cookies)
    assert r.status_code == 200 and r.json()["checkout_url"] == "https://stripe.test/pay"
    o = get_order(r.json()["order_id"])
    assert o.status == "pending" and o.amount_cents == 3 * p.price_cents and o.stripe_session_id == "cs_new_1"
    assert o.items[0].unit_price_cents == p.price_cents and stripe_ok == [(o.id, "buyer@example.com")]


@pytest.mark.parametrize("body", [{"product_id": 999999, "quantity": 1}])
def test_unknown_product_404(stripe_ok, body):
    _, cookies = make_user()
    assert client.post("/api/checkout", json=body, cookies=cookies).status_code == 404


def test_hidden_product_404(stripe_ok):
    _, cookies = make_user()
    p = product()
    with SessionLocal() as db:
        db.get(Product, p.id).is_active = False
        db.commit()
    assert client.post("/api/checkout", json={"product_id": p.id, "quantity": 1}, cookies=cookies).status_code == 404


@pytest.mark.parametrize("qty", [0, 11])
def test_quantity_bounds(stripe_ok, qty):
    _, cookies = make_user()
    assert client.post("/api/checkout", json={"product_id": product().id, "quantity": qty}, cookies=cookies).status_code == 422


def test_stripe_not_configured_marks_order_failed(monkeypatch):
    def boom(order, email):
        raise StripeNotConfigured("нет ключа")

    monkeypatch.setattr("app.services.checkout.create_checkout_session", boom)
    _, cookies = make_user()
    r = client.post("/api/checkout", json={"product_id": product().id, "quantity": 1}, cookies=cookies)
    assert r.status_code == 500
    with SessionLocal() as db:
        assert db.scalar(select(Order.status)) == "failed"


def test_stripe_error_gives_502_and_failed_order(monkeypatch):
    def boom(order, email):
        raise stripe.APIConnectionError("down")

    monkeypatch.setattr("app.services.checkout.create_checkout_session", boom)
    _, cookies = make_user()
    r = client.post("/api/checkout", json={"product_id": product().id, "quantity": 1}, cookies=cookies)
    assert r.status_code == 502
    with SessionLocal() as db:
        assert db.scalar(select(Order.status)) == "failed"


# --- Повторная оплата ---------------------------------------------------------------------------

def fake_session(status, oid, sid="cs_test_1"):
    s = SimpleNamespace(id=sid, status=status, url="https://stripe.test/existing")
    s.to_dict = lambda: {"id": sid, "payment_status": "paid", "amount_total": get_order(oid).amount_cents, "currency": "usd", "client_reference_id": str(oid)}
    return s


def test_pay_other_users_order_is_404(stripe_ok):
    owner, _ = make_user(email="owner@example.com")
    _, cookies = make_user(email="thief@example.com")
    assert client.post(f"/api/orders/{make_order(owner)}/pay", cookies=cookies).status_code == 404


def test_pay_non_pending_order_is_409(stripe_ok):
    uid, cookies = make_user()
    assert client.post(f"/api/orders/{make_order(uid, status='paid')}/pay", cookies=cookies).status_code == 409


def test_pay_reuses_open_session(monkeypatch, stripe_ok):
    uid, cookies = make_user()
    oid = make_order(uid)
    monkeypatch.setattr("app.services.checkout.retrieve_checkout_session", lambda sid: fake_session("open", oid))
    r = client.post(f"/api/orders/{oid}/pay", cookies=cookies)
    assert r.status_code == 200 and r.json()["checkout_url"] == "https://stripe.test/existing" and stripe_ok == []


def test_pay_creates_new_session_when_expired(monkeypatch, stripe_ok):
    uid, cookies = make_user()
    oid = make_order(uid)
    monkeypatch.setattr("app.services.checkout.retrieve_checkout_session", lambda sid: fake_session("expired", oid))
    r = client.post(f"/api/orders/{oid}/pay", cookies=cookies)
    assert r.status_code == 200 and len(stripe_ok) == 1 and get_order(oid).stripe_session_id == "cs_new_1"


def test_pay_already_completed_does_not_charge_twice(monkeypatch, stripe_ok):
    """Покупатель уже заплатил, webhook не дошёл: новую сессию создавать нельзя, заказ подтверждается по данным Stripe."""
    uid, cookies = make_user()
    oid = make_order(uid)
    monkeypatch.setattr("app.services.checkout.retrieve_checkout_session", lambda sid: fake_session("complete", oid))
    r = client.post(f"/api/orders/{oid}/pay", cookies=cookies)
    assert r.status_code == 409 and stripe_ok == []
    assert get_order(oid).status == "paid"
