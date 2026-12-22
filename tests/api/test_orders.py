"""Заказы пользователя: только свои."""

from fastapi.testclient import TestClient

from app.main import app
from tests.fakes.auth import make_user
from tests.fakes.orders import make_order

client = TestClient(app)


def test_requires_login():
    assert client.get("/api/orders").status_code == 401
    assert client.get("/api/orders/by-session/cs_1").status_code == 401


def test_lists_only_own_orders_newest_first():
    me, cookies = make_user(email="me@example.com")
    other, _ = make_user(email="other@example.com")
    a = make_order(me, session_id="cs_a")
    b = make_order(me, session_id="cs_b", qty=3)
    make_order(other, session_id="cs_c")
    data = client.get("/api/orders", cookies=cookies).json()
    assert [o["id"] for o in data] == [b, a]
    assert data[0]["items"][0]["quantity"] == 3 and data[0]["items"][0]["product_name"]


def test_order_by_session_hides_foreign_orders():
    me, cookies = make_user(email="me@example.com")
    other, _ = make_user(email="other@example.com")
    make_order(me, session_id="cs_mine")
    make_order(other, session_id="cs_theirs")
    assert client.get("/api/orders/by-session/cs_mine", cookies=cookies).status_code == 200
    assert client.get("/api/orders/by-session/cs_theirs", cookies=cookies).status_code == 404  # 404, а не 403
