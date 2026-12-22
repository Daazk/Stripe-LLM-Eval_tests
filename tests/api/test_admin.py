"""Админка: права, правка товаров и категорий, черновик описания через LLM (модель подменена)."""

import pytest
from fastapi.testclient import TestClient

from app.api import admin as admin_api
from app.llm.client import DescriptionDraft, LLMNotConfigured, LLMRefused
from app.main import app
from tests.fakes.auth import make_user

client = TestClient(app)


@pytest.fixture
def admin():
    return make_user(email="admin@example.com", admin=True)[1]


@pytest.fixture
def category(admin):
    r = client.post("/api/admin/categories", json={"name": "ZZ Тестовая категория"}, cookies=admin)
    assert r.status_code == 201
    return r.json()["name"]


def new_product(admin, category, name="ZZ Товар", price=1500):
    r = client.post("/api/admin/products", json={"name": name, "price_cents": price, "category": category, "description": "d"}, cookies=admin)
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.parametrize("method,path", [("get", "/api/admin/products"), ("get", "/api/admin/categories"),
                                         ("post", "/api/admin/categories"), ("patch", "/api/admin/products/1"),
                                         ("post", "/api/admin/products/1/description-draft")])
def test_requires_login_and_admin_role(method, path):
    assert client.request(method.upper(), path, json={}).status_code == 401
    _, cookies = make_user(email="plain@example.com")
    assert client.request(method.upper(), path, json={}, cookies=cookies).status_code == 403


def test_category_create_slug_and_duplicates(admin):
    r = client.post("/api/admin/categories", json={"name": "ZZ Наборы для дома"}, cookies=admin)
    assert r.status_code == 201 and r.json()["slug"] == "zz-nabory-dlya-doma" and r.json()["count"] == 0
    assert client.post("/api/admin/categories", json={"name": "zz наборы для дома"}, cookies=admin).status_code == 409  # без учёта регистра
    assert client.post("/api/admin/categories", json={"name": "!!!"}, cookies=admin).status_code == 422


def test_empty_categories_visible_to_admin_only(admin, category):
    assert category in [c["name"] for c in client.get("/api/admin/categories", cookies=admin).json()]
    assert category not in [c["name"] for c in client.get("/api/categories").json()]


def test_product_create_validations(admin, category):
    pid = new_product(admin, category)
    assert client.post("/api/admin/products", json={"name": "zz товар", "price_cents": 100, "category": category}, cookies=admin).status_code == 409
    assert client.post("/api/admin/products", json={"name": "ZZ другой", "price_cents": 100, "category": "нет такой"}, cookies=admin).status_code == 404
    assert client.post("/api/admin/products", json={"name": "ZZ x", "price_cents": 0, "category": category}, cookies=admin).status_code == 422
    assert client.get(f"/api/products/{pid}").json()["price_cents"] == 1500  # сразу виден на витрине


def test_product_update_rules(admin, category):
    a = new_product(admin, category, "ZZ A")
    b = new_product(admin, category, "ZZ B")
    ok = client.patch(f"/api/admin/products/{a}", json={"price_cents": 999, "description": "  новое  "}, cookies=admin)
    assert ok.status_code == 200 and ok.json()["price_cents"] == 999 and ok.json()["description"] == "новое"
    assert client.patch(f"/api/admin/products/{a}", json={"name": "zz b"}, cookies=admin).status_code == 409
    assert client.patch(f"/api/admin/products/{a}", json={"name": "  "}, cookies=admin).status_code == 422
    assert client.patch(f"/api/admin/products/{a}", json={"category": "нет такой"}, cookies=admin).status_code == 404
    assert client.patch("/api/admin/products/999999", json={"price_cents": 1}, cookies=admin).status_code == 404
    assert client.patch(f"/api/admin/products/{a}", json={"price_cents": None}, cookies=admin).json()["price_cents"] == 999  # null для обязательных пропускается


def test_hidden_product_visible_only_in_admin_list(admin, category):
    pid = new_product(admin, category)
    client.patch(f"/api/admin/products/{pid}", json={"is_active": False}, cookies=admin)
    assert client.get(f"/api/products/{pid}").status_code == 404
    listed = client.get("/api/admin/products", params={"q": "ZZ Товар"}, cookies=admin).json()
    assert [p["id"] for p in listed["items"]] == [pid] and listed["items"][0]["is_active"] is False


def test_make_slug():
    assert admin_api.make_slug("Одежда и обувь") == "odezhda-i-obuv"
    assert admin_api.make_slug("  A--b  ") == "a-b"


# --- Черновик описания ------------------------------------------------------------------------------

def test_description_draft_calls_model_and_does_not_save(admin, category, monkeypatch):
    pid = new_product(admin, category)
    seen = {}

    async def fake(name, current, hints, **kwargs):
        seen.update(name=name, current=current, hints=hints, meta=kwargs["langsmith_extra"]["metadata"])
        return DescriptionDraft(description="Новое описание.", highlights=["a", "b", "c"])

    monkeypatch.setattr(admin_api, "generate_description", fake)
    r = client.post(f"/api/admin/products/{pid}/description-draft", json={"hints": "кратко"}, cookies=admin)
    assert r.status_code == 200 and r.json()["description"] == "Новое описание."
    assert seen["hints"] == "кратко" and set(seen["meta"]) == {"user_id", "product_id", "prompt_version", "model"}  # без email и имён
    assert client.get(f"/api/products/{pid}").json()["description"] == "d"  # в базу не пишется


def test_description_draft_errors_and_limit(admin, category, monkeypatch):
    pid = new_product(admin, category)

    async def refuse(*a, **k):
        raise LLMRefused("нет")

    monkeypatch.setattr(admin_api, "generate_description", refuse)
    assert client.post(f"/api/admin/products/{pid}/description-draft", json={}, cookies=admin).status_code == 422
    assert client.post("/api/admin/products/999999/description-draft", json={}, cookies=admin).status_code == 404

    async def unconfigured(*a, **k):
        raise LLMNotConfigured("нет ключа")

    monkeypatch.setattr(admin_api, "generate_description", unconfigured)
    assert client.post(f"/api/admin/products/{pid}/description-draft", json={}, cookies=admin).status_code == 503
