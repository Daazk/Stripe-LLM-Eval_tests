"""Корзина на сервере: добавление, лимиты, скрытые товары, оформление."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import SessionLocal
from app.main import app
from app.models import CartItem, Order, Product
from tests.fakes.auth import make_user

client = TestClient(app)


def pids(n):
    with SessionLocal() as db:
        return [p.id for p in db.scalars(select(Product).where(Product.is_active).order_by(Product.id).limit(n))]


@pytest.fixture
def user():
    return make_user()[1]


def add(cookies, pid, qty=1):
    return client.post("/api/cart/items", json={"product_id": pid, "quantity": qty}, cookies=cookies)


def test_requires_login():
    assert client.get("/api/cart").status_code == 401
    assert client.post("/api/cart/items", json={"product_id": 1, "quantity": 1}).status_code == 401


def test_empty_cart(user):
    cart = client.get("/api/cart", cookies=user).json()
    assert cart["items"] == [] and cart["count"] == 0 and cart["total_cents"] == 0


def test_add_accumulates_and_caps_at_ten(user):
    p = pids(1)[0]
    add(user, p, 4)
    assert add(user, p, 4).json()["items"][0]["quantity"] == 8
    cart = add(user, p, 4).json()
    assert cart["items"][0]["quantity"] == 10 and cart["count"] == 10
    assert cart["total_cents"] == 10 * cart["items"][0]["unit_price_cents"]  # цена из БД


@pytest.mark.parametrize("qty", [0, 11])
def test_quantity_bounds(user, qty):
    assert add(user, pids(1)[0], qty).status_code == 422


def test_unknown_and_hidden_product_cannot_be_added(user):
    assert add(user, 999999).status_code == 404
    p = pids(1)[0]
    with SessionLocal() as db:
        db.get(Product, p).is_active = False
        db.commit()
    assert add(user, p).status_code == 404


def test_cart_is_per_user():
    _, a = make_user(email="a@example.com")
    _, b = make_user(email="b@example.com")
    add(a, pids(1)[0], 2)
    assert client.get("/api/cart", cookies=b).json()["count"] == 0


def test_set_and_remove_item(user):
    p = pids(1)[0]
    add(user, p)
    assert client.patch(f"/api/cart/items/{p}", json={"quantity": 7}, cookies=user).json()["count"] == 7
    assert client.patch(f"/api/cart/items/{p}", json={"quantity": 11}, cookies=user).status_code == 422
    assert client.patch("/api/cart/items/999999", json={"quantity": 1}, cookies=user).status_code == 404
    assert client.delete(f"/api/cart/items/{p}", cookies=user).json()["items"] == []


def test_clear_cart(user):
    for p in pids(3):
        add(user, p)
    assert client.delete("/api/cart", cookies=user).json()["count"] == 0


def test_at_most_twenty_distinct_products(user):
    ids = pids(21)
    for p in ids[:20]:
        assert add(user, p).status_code == 200
    assert add(user, ids[20]).status_code == 409
    assert add(user, ids[0]).status_code == 200  # уже лежащий товар можно добавлять


def test_hidden_products_disappear_from_cart_view(user):
    a, b = pids(2)
    add(user, a); add(user, b)
    with SessionLocal() as db:
        db.get(Product, a).is_active = False
        db.commit()
    assert [i["product_id"] for i in client.get("/api/cart", cookies=user).json()["items"]] == [b]


def test_checkout_empty_cart_is_409(user):
    assert client.post("/api/cart/checkout", cookies=user).status_code == 409


def test_checkout_creates_one_order_with_db_prices_and_clears_cart(monkeypatch, user):
    monkeypatch.setattr("app.services.checkout.create_checkout_session", lambda order, email: SimpleNamespace(id="cs_cart", url="https://stripe.test/c"))
    a, b = pids(2)
    add(user, a, 2); add(user, b, 3)
    r = client.post("/api/cart/checkout", cookies=user)
    assert r.status_code == 200 and r.json()["checkout_url"] == "https://stripe.test/c"
    with SessionLocal() as db:
        order = db.scalar(select(Order))
        assert len(order.items) == 2 and order.status == "pending" and order.stripe_session_id == "cs_cart"
        assert order.amount_cents == sum(i.quantity * i.unit_price_cents for i in order.items)
        assert db.scalar(select(CartItem)) is None  # корзина очищена после создания страницы оплаты


def test_failed_stripe_keeps_cart_content(monkeypatch, user):
    import stripe

    def boom(order, email):
        raise stripe.APIConnectionError("down")

    monkeypatch.setattr("app.services.checkout.create_checkout_session", boom)
    add(user, pids(1)[0], 2)
    assert client.post("/api/cart/checkout", cookies=user).status_code == 502
    assert client.get("/api/cart", cookies=user).json()["count"] == 2
