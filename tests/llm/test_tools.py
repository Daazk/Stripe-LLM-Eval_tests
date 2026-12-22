"""Инструменты чат-ассистента: поиск, карточка, свои заказы, кнопка покупки. Модель их не обходит: user_id приходит от сервера."""

import json

import pytest
from sqlalchemy import select

from app.llm import tools
from app.llm.tools import ToolContext, execute_tool
from app.models import Product
from tests.fakes.asyncdb import run_async
from tests.fakes.auth import make_user
from tests.fakes.orders import make_order


@pytest.fixture(autouse=True)
def fresh_category_cache(monkeypatch):
    monkeypatch.setattr(tools, "_categories_cache", None)


def call(name, args, user_id=0, ctx_holder=None):
    async def go(db):
        ctx = ToolContext(db=db, user_id=user_id)
        text, is_error = await execute_tool(name, args, ctx)
        if ctx_holder is not None:
            ctx_holder.append(ctx)
        return json.loads(text), is_error

    return run_async(go)


def first_products(n=4):
    async def go(db):
        return list(await db.scalars(select(Product).where(Product.is_active).order_by(Product.id).limit(n)))
    return run_async(go)


def test_search_returns_products_total_and_categories():
    out, err = call("search_products", {"limit": 3})
    assert not err and out["count"] == 3 and out["total_matches"] > 3 and out["available_categories"]
    assert {"id", "name", "price", "category"} <= set(out["products"][0])


def test_search_by_text_and_price_ceiling():
    p = first_products(1)[0]
    out, _ = call("search_products", {"query": p.name[:6]})
    assert any(x["id"] == p.id for x in out["products"])
    cheap, _ = call("search_products", {"max_price": 10, "limit": 10})
    assert all(float(x["price"].split()[0]) <= 10 for x in cheap["products"])


def test_search_sorting_by_price():
    asc, _ = call("search_products", {"order_by": "price_asc", "limit": 5})
    prices = [float(x["price"].split()[0]) for x in asc["products"]]
    assert prices == sorted(prices)


def test_category_is_matched_case_insensitively_and_unknown_gives_hint():
    cat = first_products(1)[0].category
    out, err = call("search_products", {"category": cat.upper()})
    assert not err and out["count"] > 0 and all(p["category"] == cat for p in out["products"])
    out, err = call("search_products", {"category": "несуществующая"})
    assert err and cat in out["error"]


def test_hidden_products_are_invisible():
    p = first_products(1)[0]

    async def hide(db):
        (await db.get(Product, p.id)).is_active = False
        await db.commit()

    run_async(hide)
    assert all(x["id"] != p.id for x in call("search_products", {"limit": 10})[0]["products"])
    assert call("get_product", {"product_id": p.id})[1] is True
    assert call("propose_purchase", {"product_id": p.id})[1] is True


def test_description_is_truncated_for_the_model():
    p = first_products(1)[0]

    async def edit(db):
        (await db.get(Product, p.id)).description = "я" * 900
        await db.commit()

    run_async(edit)
    out, _ = call("get_product", {"product_id": p.id})
    assert len(out["description"]) == tools.MAX_DESCRIPTION_CHARS


def test_get_my_orders_returns_only_own_orders():
    me, _ = make_user(email="me@example.com")
    other, _ = make_user(email="other@example.com")
    mine = make_order(me, session_id="cs_a")
    make_order(other, session_id="cs_b")
    out, err = call("get_my_orders", {}, user_id=me)
    assert not err and [o["order_id"] for o in out["orders"]] == [mine]
    # модель не может подставить чужой user_id: такого аргумента у инструмента нет
    out, err = call("get_my_orders", {"user_id": other}, user_id=me)
    assert [o["order_id"] for o in out["orders"]] == [mine]


def test_get_my_orders_status_filter():
    me, _ = make_user()
    make_order(me, status="paid", session_id="cs_a")
    make_order(me, status="pending", session_id="cs_b")
    out, _ = call("get_my_orders", {"status": "paid"}, user_id=me)
    assert out["count"] == 1 and out["orders"][0]["status"] == "paid"
    assert call("get_my_orders", {"status": "hacked"}, user_id=me)[1] is True


def test_propose_purchase_adds_button_and_does_not_create_order():
    p = first_products(1)[0]
    holder = []
    out, err = call("propose_purchase", {"product_id": p.id, "quantity": 2}, ctx_holder=holder)
    assert not err and out["status"] == "shown_to_user"
    assert holder[0].actions == [{"type": "buy", "product_id": p.id, "product_name": p.name, "quantity": 2, "total": out["total"]}]

    async def orders(db):
        from app.models import Order
        return len((await db.scalars(select(Order))).all())

    assert run_async(orders) == 0


def test_propose_same_product_replaces_button_and_cap_of_three():
    p1, p2, p3, p4 = first_products(4)

    async def go(db):
        ctx = ToolContext(db=db, user_id=0)
        await execute_tool("propose_purchase", {"product_id": p1.id, "quantity": 1}, ctx)
        await execute_tool("propose_purchase", {"product_id": p1.id, "quantity": 5}, ctx)
        assert len(ctx.actions) == 1 and ctx.actions[0]["quantity"] == 5
        await execute_tool("propose_purchase", {"product_id": p2.id}, ctx)
        await execute_tool("propose_purchase", {"product_id": p3.id}, ctx)
        text, err = await execute_tool("propose_purchase", {"product_id": p4.id}, ctx)
        return len(ctx.actions), err, text

    n, err, text = run_async(go)
    assert n == 3 and err is True and "не больше" in text


@pytest.mark.parametrize("name,args", [
    ("propose_purchase", {"product_id": 1, "quantity": 11}),
    ("propose_purchase", {"product_id": 0}),
    ("search_products", {"limit": 99}),
    ("search_products", {"order_by": "random"}),
    ("get_product", {}),
])
def test_invalid_arguments_return_error_not_exception(name, args):
    out, err = call(name, args)
    assert err and "Неверные аргументы" in out["error"]


def test_unknown_tool():
    out, err = call("drop_database", {})
    assert err and "Неизвестный инструмент" in out["error"]


def test_tool_catalog_matches_handlers():
    assert {t["name"] for t in tools.TOOLS} == set(tools._HANDLERS)
    assert "user_id" not in json.dumps(tools.TOOLS)  # у модели нет аргумента «чей пользователь»
