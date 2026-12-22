"""Каталог: фильтры, поиск, пагинация, скрытые товары, категории."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import SessionLocal
from app.main import app
from app.models import Product

client = TestClient(app)


def listing(**params):
    r = client.get("/api/products", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_pagination_shape_and_consistency():
    first = listing(page_size=5)
    assert len(first["items"]) == 5 and first["page"] == 1 and first["total"] > 5
    assert first["pages"] == -(-first["total"] // 5)
    second = listing(page_size=5, page=2)
    assert {p["id"] for p in first["items"]}.isdisjoint(p["id"] for p in second["items"])


def test_page_beyond_range_gives_last_page():
    last = listing(page_size=10, page=99999)
    assert last["page"] == last["pages"] and last["items"]


@pytest.mark.parametrize("params", [{"page_size": 51}, {"page_size": 0}, {"page": 0}, {"sort": "random"}, {"q": "x" * 101}])
def test_invalid_listing_params_are_rejected(params):
    assert client.get("/api/products", params=params).status_code == 422


def test_sorting():
    asc = [p["price_cents"] for p in listing(sort="price_asc", page_size=20)["items"]]
    desc = [p["price_cents"] for p in listing(sort="price_desc", page_size=20)["items"]]
    assert asc == sorted(asc) and desc == sorted(desc, reverse=True)
    names = [p["name"] for p in listing(sort="name", page_size=20)["items"]]
    assert names == sorted(names)


def test_search_and_category_filter_and_featured():
    anyone = listing(page_size=1)["items"][0]
    found = listing(q=anyone["name"][:5].lower(), page_size=50)
    assert any(p["id"] == anyone["id"] for p in found["items"])
    cat = anyone["category"]
    assert all(p["category"] == cat for p in listing(category=cat, page_size=50)["items"])
    assert all(p["featured"] for p in listing(featured="true", page_size=50)["items"])


def test_like_wildcards_are_literal():
    assert listing(q="%")["total"] == 0 and listing(q="_")["total"] == 0


def test_hidden_product_is_not_listed_and_404():
    pid = listing(page_size=1)["items"][0]["id"]
    with SessionLocal() as db:
        db.get(Product, pid).is_active = False
        db.commit()
    assert all(p["id"] != pid for p in listing(page_size=50)["items"])
    assert client.get(f"/api/products/{pid}").status_code == 404


def test_product_card_exposes_price_currency_and_sku():
    p = listing(page_size=1)["items"][0]
    card = client.get(f"/api/products/{p['id']}").json()
    assert card["price_cents"] > 0 and card["currency"] == "usd" and card["sku"].startswith("SHOP-")
    assert client.get("/api/products/999999").status_code == 404


def test_categories_have_counts_matching_listing():
    cats = client.get("/api/categories").json()
    assert cats and all(c["count"] > 0 for c in cats)
    with SessionLocal() as db:
        active = len(db.scalars(select(Product).where(Product.is_active)).all())
    assert sum(c["count"] for c in cats) == active
