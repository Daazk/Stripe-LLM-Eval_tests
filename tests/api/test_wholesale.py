"""Эндпоинт /api/wholesale: валидация, цены из БД, дубли, лимиты, постановка в очередь."""

import uuid
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.database import SessionLocal
from app.main import app
from app.models import Product
from app.models.wholesale import WholesaleRequest

client = TestClient(app)


@pytest.fixture
def queued(monkeypatch):
    """Подменяет постановку в очередь и запоминает id."""
    calls = []
    monkeypatch.setattr("app.routers.wholesale.enqueue", lambda rid: calls.append(rid))
    return calls


def products(n=2):
    with SessionLocal() as db:
        return list(db.scalars(select(Product).where(Product.is_active).order_by(Product.id).limit(n)))


def payload(**over):
    p1, p2 = products()
    data = {
        "idempotency_key": uuid.uuid4().hex, "name": "Иван Петров", "company": "ООО Ромашка", "email": "ivan@example.com",
        "phone": "+7 900 123-45-67", "comment": "Нужна доставка", "consent": True, "website": "",
        "items": [{"product_id": p1.id, "quantity": 15}, {"product_id": p2.id, "quantity": 10}],
    }
    data.update(over)
    return data


def rows():
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(WholesaleRequest))


def test_creates_pending_request_with_prices_from_db(queued):
    p1, p2 = products()
    # Клиент пытается подсунуть свою цену и название: сервер их игнорирует
    body = payload()
    body["items"][0].update(price_cents=1, unit_price_cents=1, name="Подделка")
    r = client.post("/api/wholesale", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["number"] == "WS-00001" and out["duplicate"] is False and out["status"] == "accepted"
    assert queued == [out["id"]]  # в очередь ушёл только id
    with SessionLocal() as db:
        req = db.get(WholesaleRequest, out["id"])
        assert req.status == "pending" and req.attempts == 0 and req.consent_at is not None
        assert req.total_quantity == 25
        assert req.total_cents == 15 * p1.price_cents + 10 * p2.price_cents
        by_pid = {i.product_id: i for i in req.items}
        assert by_pid[p1.id].unit_price_cents == p1.price_cents and by_pid[p1.id].name == p1.name
        assert by_pid[p1.id].sku == p1.sku


def test_same_product_in_two_lines_is_merged(queued):
    p1, _ = products()
    body = payload(items=[{"product_id": p1.id, "quantity": 12}, {"product_id": p1.id, "quantity": 12}])
    out = client.post("/api/wholesale", json=body).json()
    with SessionLocal() as db:
        items = db.get(WholesaleRequest, out["id"]).items
        assert len(items) == 1 and items[0].quantity == 24


@pytest.mark.parametrize("change,fragment", [
    ({"consent": False}, "согласие"),
    ({"email": "не-почта"}, "email"),
    ({"phone": "abc"}, "телефон"),
    ({"name": "   "}, "имя"),
    ({"items": []}, ""),
    ({"idempotency_key": "short"}, ""),
])
def test_validation_errors(queued, change, fragment):
    r = client.post("/api/wholesale", json=payload(**change))
    assert r.status_code == 422
    assert fragment.lower() in r.text.lower()
    assert rows() == 0 and queued == []


def test_below_minimum_quantity(queued):
    p1, _ = products()
    r = client.post("/api/wholesale", json=payload(items=[{"product_id": p1.id, "quantity": 19}]))
    assert r.status_code == 422 and "20" in r.json()["detail"]
    assert rows() == 0


def test_quantity_over_line_limit_and_zero(queued):
    p1, _ = products()
    assert client.post("/api/wholesale", json=payload(items=[{"product_id": p1.id, "quantity": 10_001}])).status_code == 422
    assert client.post("/api/wholesale", json=payload(items=[{"product_id": p1.id, "quantity": 0}])).status_code == 422


def test_unknown_and_hidden_product_rejected(queued):
    p1, p2 = products()
    r = client.post("/api/wholesale", json=payload(items=[{"product_id": 999_999, "quantity": 30}]))
    assert r.status_code == 422 and "каталог" in r.json()["detail"]
    with SessionLocal() as db:
        db.get(Product, p2.id).is_active = False
        db.commit()
    r = client.post("/api/wholesale", json=payload(items=[{"product_id": p1.id, "quantity": 15}, {"product_id": p2.id, "quantity": 10}]))
    assert r.status_code == 422
    assert rows() == 0


def test_double_submit_same_key_gives_one_request(queued):
    body = payload()
    first = client.post("/api/wholesale", json=body).json()
    second = client.post("/api/wholesale", json=body).json()
    assert second["id"] == first["id"] and second["duplicate"] is True
    assert rows() == 1 and queued == [first["id"]]


def test_same_content_other_key_is_duplicate(queued):
    first = client.post("/api/wholesale", json=payload()).json()
    second = client.post("/api/wholesale", json=payload(idempotency_key=uuid.uuid4().hex)).json()
    assert second["id"] == first["id"] and second["duplicate"] is True
    assert rows() == 1
    # другой состав = другая заявка
    p1, _ = products()
    third = client.post("/api/wholesale", json=payload(idempotency_key=uuid.uuid4().hex, items=[{"product_id": p1.id, "quantity": 30}]))
    assert third.json()["id"] != first["id"] and rows() == 2


def test_honeypot_is_silently_dropped(queued):
    r = client.post("/api/wholesale", json=payload(website="http://spam"))
    assert r.status_code == 200 and rows() == 0 and queued == []


def test_rate_limit_per_ip(queued):
    from app.core.config import settings

    for i in range(settings.wholesale_requests_per_hour_per_ip):
        p1, p2 = products()
        body = payload(email=f"u{i}@example.com")
        assert client.post("/api/wholesale", json=body).status_code == 200
    assert client.post("/api/wholesale", json=payload(email="late@example.com")).status_code == 429


def test_broker_down_does_not_lose_request_or_delay_answer(monkeypatch):
    from kombu.exceptions import OperationalError

    boom = MagicMock(side_effect=OperationalError("broker down"))
    monkeypatch.setattr("app.tasks.wholesale.send_to_odoo.delay", boom)
    r = client.post("/api/wholesale", json=payload())
    assert r.status_code == 200  # покупатель получил ответ
    assert boom.called
    with SessionLocal() as db:
        assert db.scalar(select(WholesaleRequest.status)) == "pending"  # заявка в БД, её подберёт beat


def test_task_receives_only_id(monkeypatch):
    delay = MagicMock()
    monkeypatch.setattr("app.tasks.wholesale.send_to_odoo.delay", delay)
    out = client.post("/api/wholesale", json=payload()).json()
    delay.assert_called_once_with(out["id"])


def test_request_is_committed_before_enqueue(monkeypatch):
    seen = {}

    def check(rid):
        with SessionLocal() as db:  # отдельное соединение видит только закоммитенное
            seen["status"] = db.scalar(select(WholesaleRequest.status).where(WholesaleRequest.id == rid))

    monkeypatch.setattr("app.tasks.wholesale.send_to_odoo.delay", check)
    client.post("/api/wholesale", json=payload())
    assert seen["status"] == "pending"


def test_config_endpoint():
    r = client.get("/api/wholesale/config").json()
    assert r["min_total_quantity"] == 20


def test_admin_retry_only_for_failed(queued):
    from app.core.deps import require_admin

    app.dependency_overrides[require_admin] = lambda: object()
    try:
        out = client.post("/api/wholesale", json=payload()).json()
        assert client.post(f"/api/admin/wholesale/{out['id']}/retry").status_code == 409  # pending: нечего повторять
        with SessionLocal() as db:
            req = db.get(WholesaleRequest, out["id"])
            req.status, req.attempts, req.last_error = "failed", 5, "x"
            db.commit()
        queued.clear()
        r = client.post(f"/api/admin/wholesale/{out['id']}/retry")
        assert r.status_code == 200 and r.json()["status"] == "pending" and r.json()["attempts"] == 0
        assert queued == [out["id"]]
        assert client.post("/api/admin/wholesale/999/retry").status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_admin_endpoints_require_admin():
    assert client.get("/api/admin/wholesale").status_code == 401
    assert client.post("/api/admin/wholesale/1/retry").status_code == 401


def test_rejected_attempts_do_not_burn_rate_limit(queued):
    from app.core.config import settings

    p1, _ = products()
    for _ in range(settings.wholesale_requests_per_hour_per_ip + 3):  # мало штук: 422, лимит не тратится
        assert client.post("/api/wholesale", json=payload(items=[{"product_id": p1.id, "quantity": 1}])).status_code == 422
    assert client.post("/api/wholesale", json=payload()).status_code == 200
