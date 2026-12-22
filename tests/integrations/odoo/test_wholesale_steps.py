"""Шаги отправки заявки в Odoo по отдельности: поиск до создания (идемпотентность) и содержимое записей."""

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.integrations.odoo import client as oc
from app.integrations.odoo import wholesale as steps
from app.models.wholesale import WholesaleRequest
from tests.fakes.odoo import FakeOdoo
from tests.services.test_wholesale_processing import make_request


@pytest.fixture
def req():
    rid = make_request()
    with SessionLocal() as db:
        r = db.scalar(select(WholesaleRequest).where(WholesaleRequest.id == rid))
        db.expunge(r)
        yield r


def test_like_escape_protects_wildcards():
    assert steps._like_escape("john_doe@x.com") == "john\\_doe@x.com"
    assert steps._like_escape("50%@x") == "50\\%@x"


def test_titles_are_stable_markers(req):
    assert steps.lead_title(req) == f"Опт {req.number}: Ромашка"
    assert req.number in steps.activity_summary(req)


def test_ensure_partner_is_idempotent_and_keeps_company(req):
    o = FakeOdoo()
    first = steps.ensure_partner(o, req)
    assert steps.ensure_partner(o, req) == first and o.count("res.partner") == 1
    assert o.db["res.partner"][first]["company_name"] == "Ромашка"


def test_ensure_lead_creates_opportunity_once_with_escaped_description(req):
    o = FakeOdoo()
    req.odoo_partner_id = 5
    lead = steps.ensure_lead(o, req)
    assert steps.ensure_lead(o, req) == lead and o.count("crm.lead") == 1
    rec = o.db["crm.lead"][lead]
    assert rec["type"] == "opportunity" and rec["partner_id"] == 5 and rec["email_from"] == req.email
    assert "&lt;b&gt;привет&lt;/b&gt;" in rec["description"] and "<b>" not in rec["description"]
    assert o.count("crm.tag") == 2  # «Опт» и «Сайт»; повтор теги не дублирует
    steps.ensure_lead(o, req)
    assert o.count("crm.tag") == 2


def test_resolve_product_finds_existing_without_creating():
    o = FakeOdoo()
    o.db["product.product"][9] = {"id": 9, "active": True, "default_code": "SHOP-1"}
    assert steps.resolve_product(o, "SHOP-1", "Товар", 1000) == 9 and o.count("product.product") == 1


def test_resolve_product_creates_from_catalog_data():
    o = FakeOdoo()
    pid = steps.resolve_product(o, "SHOP-7", "Кружка", 1250)
    rec = o.db["product.product"][pid]
    assert rec["default_code"] == "SHOP-7" and rec["list_price"] == 12.5 and rec["name"] == "Кружка"


def test_resolve_product_archived_is_data_error():
    o = FakeOdoo()
    o.db["product.product"][9] = {"id": 9, "active": False, "default_code": "SHOP-1"}
    with pytest.raises(oc.UnknownProduct, match="архивирован"):
        steps.resolve_product(o, "SHOP-1", "Товар", 1000)


def test_resolve_product_autocreate_off(monkeypatch):
    monkeypatch.setattr(settings, "wholesale_autocreate_products", False)
    with pytest.raises(oc.UnknownProduct, match="не найден"):
        steps.resolve_product(FakeOdoo(), "SHOP-404", "Нет", 100)
    assert steps.resolve_product(FakeOdoo(), "SHOP-1", "Есть", 100, autocreate=True)  # sync_catalog создаёт всегда


@pytest.mark.parametrize("sku", [None, ""])
def test_resolve_product_requires_sku(sku):
    with pytest.raises(oc.UnknownProduct, match="нет артикула"):
        steps.resolve_product(FakeOdoo(), sku, "Без артикула", 100)


def test_ensure_quotation_links_lead_and_is_idempotent(req):
    o = FakeOdoo()
    req.odoo_partner_id, req.odoo_lead_id = 5, 7
    for i in req.items:
        i.odoo_product_id = 100 + i.id
    order = steps.ensure_quotation(o, req)
    assert steps.ensure_quotation(o, req) == order and o.count("sale.order") == 1
    rec = o.db["sale.order"][order]
    assert rec["opportunity_id"] == 7 and rec["partner_id"] == 5 and rec["client_order_ref"] == req.number
    qty = sorted(cmd[2]["product_uom_qty"] for cmd in rec["order_line"])
    assert qty == [10, 15]


def test_ensure_activity_is_idempotent(req):
    o = FakeOdoo()
    req.odoo_lead_id = 7
    first = steps.ensure_activity(o, req)
    assert steps.ensure_activity(o, req) == first and o.count("mail.activity") == 1
    assert o.db["mail.activity"][first]["summary"] == steps.activity_summary(req)
