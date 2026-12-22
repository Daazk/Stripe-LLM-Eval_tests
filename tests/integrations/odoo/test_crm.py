"""Регистрация синхронизирует в Odoo только контакт: сделка (crm.lead) не создаётся."""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import settings
from app.core.database import engine
from app.main import app
from app.integrations.odoo import crm as odoo
from tests.fakes.odoo import FakeOdoo


def use_fake(monkeypatch) -> FakeOdoo:
    fake = FakeOdoo()
    monkeypatch.setattr(settings, "odoo_url", "http://odoo.test")  # enabled() = True
    monkeypatch.setattr(odoo, "_client", lambda: fake)
    return fake


def test_sync_registration_creates_contact_without_lead(monkeypatch):
    fake = use_fake(monkeypatch)
    odoo.sync_registration("New.User@example.com", "Новый")
    assert fake.count("res.partner") == 1
    assert fake.count("crm.lead") == 0
    assert not any(model == "crm.lead" for model, _ in fake.calls)  # к CRM даже не обращались


def test_sync_registration_reuses_existing_contact(monkeypatch):
    fake = use_fake(monkeypatch)
    odoo.sync_registration("new.user@example.com", "Новый")
    odoo.sync_registration("NEW.USER@example.com", "Новый")  # регистр не важен
    assert fake.count("res.partner") == 1 and fake.count("crm.lead") == 0


def test_register_endpoint_triggers_contact_sync_only(monkeypatch):
    fake = use_fake(monkeypatch)
    email = f"reg_{uuid.uuid4().hex[:8]}@example.com"
    try:
        r = TestClient(app).post("/api/auth/register", json={"name": "Рег", "email": email, "password": "long-enough-pass-1"})
        assert r.status_code == 201, r.text
        assert fake.count("res.partner") == 1 and fake.count("crm.lead") == 0
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM users WHERE email = :e"), {"e": email})



# --- Оплаченный заказ -------------------------------------------------------------------------

def test_paid_order_creates_won_lead_once(monkeypatch):
    fake = use_fake(monkeypatch)
    odoo.sync_paid_order(42, "payer@example.com", "Плательщик", 12345, ["Кружка × 2"])
    odoo.sync_paid_order(42, "payer@example.com", "Плательщик", 12345, ["Кружка × 2"])  # Stripe прислал событие дважды
    assert fake.count("crm.lead") == 1 and fake.count("res.partner") == 1
    lead = next(iter(fake.db["crm.lead"].values()))
    assert lead["name"] == "Заказ #42" and lead["expected_revenue"] == 123.45 and lead["won"] is True


def test_odoo_failure_never_breaks_the_shop(monkeypatch):
    from functools import lru_cache

    fake = FakeOdoo()
    fake.fail("res.partner", "search", RuntimeError("Odoo упала"))
    monkeypatch.setattr(settings, "odoo_url", "http://odoo.test")
    monkeypatch.setattr(odoo, "_client", lru_cache(maxsize=1)(lambda: fake))
    assert odoo.sync_registration("a@example.com", "A") is None  # исключение поглощено и залогировано


def test_disabled_integration_is_noop(monkeypatch):
    monkeypatch.setattr(settings, "odoo_url", "")
    assert odoo.sync_registration("a@example.com", "A") is None
    assert odoo.sync_paid_order(1, "a@example.com", "A", 100, []) is None
