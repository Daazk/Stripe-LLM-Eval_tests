"""Отправка в Odoo: шаги, идемпотентность, повторы, частичные сбои, классификация ошибок."""

import http.client
import socket
import xmlrpc.client
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, text

from app.core.config import settings
from app.core.database import SessionLocal
from app.models import Product
from app.models.wholesale import WholesaleRequest, WholesaleRequestItem
from app.services import odoo_wholesale as ow
from app.services import wholesale as svc
from tests.fakes.odoo import FakeOdoo, down


def make_request(sku_override=None, qty=(15, 10)) -> int:
    with SessionLocal() as db:
        prods = list(db.scalars(select(Product).order_by(Product.id).limit(2)))
        req = WholesaleRequest(
            idempotency_key=f"k{db.scalar(select(func.count()).select_from(WholesaleRequest))}".ljust(16, "x"), fingerprint="f",
            name="Иван", company="Ромашка", email="john_doe@example.com", phone="+7 900 123-45-67", comment="<b>привет</b>",
            consent_at=datetime.now(timezone.utc), total_quantity=sum(qty), total_cents=1000, currency="usd",
            items=[WholesaleRequestItem(product_id=p.id, sku=(sku_override if sku_override is not None else p.sku), name=p.name,
                                        quantity=q, unit_price_cents=p.price_cents) for p, q in zip(prods, qty)],
        )
        db.add(req)
        db.commit()
        return req.id


def get(rid) -> WholesaleRequest:
    with SessionLocal() as db:
        return db.get(WholesaleRequest, rid)


def run(rid, odoo):
    return svc.process(rid, client_factory=lambda: odoo)


def make_due(rid):
    with SessionLocal() as db:
        db.execute(text("UPDATE wholesale_request SET next_attempt_at = now() - interval '1 second' WHERE id = :i"), {"i": rid})
        db.commit()


# --- Успешный путь --------------------------------------------------------------------------------

def test_happy_path_one_lead_one_linked_draft_quotation():
    rid, odoo = make_request(), FakeOdoo()
    assert run(rid, odoo).status == "done"
    req = get(rid)
    assert req.status == "done" and req.last_error is None and req.done_at is not None
    assert (odoo.count("res.partner"), odoo.count("crm.lead"), odoo.count("sale.order"), odoo.count("mail.activity")) == (1, 1, 1, 1)
    lead = odoo.db["crm.lead"][req.odoo_lead_id]
    order = odoo.db["sale.order"][req.odoo_order_id]
    assert order["opportunity_id"] == req.odoo_lead_id  # предложение связано со сделкой
    assert order["partner_id"] == req.odoo_partner_id == lead["partner_id"]
    assert order["client_order_ref"] == "WS-00001"
    assert lead["type"] == "opportunity" and "WS-00001" in lead["name"]
    assert "&lt;b&gt;" in lead["description"]  # комментарий клиента экранирован
    lines = [cmd[2] for cmd in order["order_line"]]
    assert sorted(l["product_uom_qty"] for l in lines) == [10, 15]
    assert all(l["product_id"] in odoo.db["product.product"] for l in lines)
    assert odoo.count("product.product") == 2  # товары созданы по артикулу


def test_second_run_after_done_does_nothing():
    rid, odoo = make_request(), FakeOdoo()
    run(rid, odoo)
    calls = len(odoo.calls)
    assert run(rid, odoo).status == "skipped" and len(odoo.calls) == calls


def test_existing_partner_and_product_are_reused():
    rid, odoo = make_request(), FakeOdoo()
    odoo.db["res.partner"][5] = {"id": 5, "email": "JOHN_DOE@example.com"}  # регистр и «_» в email
    run(rid, odoo)
    assert odoo.count("res.partner") == 1 and get(rid).odoo_partner_id == 5
    rid2 = make_request()  # второй заказ тех же товаров: товары уже есть
    run(rid2, odoo)
    assert odoo.count("product.product") == 2 and odoo.count("res.partner") == 1


# --- Частичные сбои и продолжение с места ---------------------------------------------------------

def test_partial_failure_contact_created_lead_not_then_resume():
    rid, odoo = make_request(), FakeOdoo()
    odoo.fail("crm.lead", "create", down())
    out = run(rid, odoo)
    assert out.status == "retry" and out.delay > 0
    req = get(rid)
    assert req.status == "pending" and req.attempts == 1 and "недоступна" in req.last_error
    assert req.odoo_partner_id and not req.odoo_lead_id  # контакт сохранён, сделки нет
    assert odoo.count("res.partner") == 1 and odoo.count("crm.lead") == 0

    assert run(rid, odoo).status == "skipped"  # рано: пауза ещё не прошла
    make_due(rid)
    assert run(rid, odoo).status == "done"
    assert odoo.count("res.partner") == 1  # контакт НЕ создан повторно
    assert (odoo.count("crm.lead"), odoo.count("sale.order")) == (1, 1)
    assert get(rid).attempts == 2


def test_resume_after_quotation_failure_does_not_duplicate_lead():
    rid, odoo = make_request(), FakeOdoo()
    odoo.fail("sale.order", "create", ow.PermanentError("Odoo отклонила запрос: нет прав"))
    assert run(rid, odoo).status == "failed"
    req = get(rid)
    assert req.status == "failed" and req.odoo_lead_id and not req.odoo_order_id
    with SessionLocal() as db:  # ручной повтор из админки
        svc.reset_for_retry(db, db.get(WholesaleRequest, rid))
    assert run(rid, odoo).status == "done"
    assert odoo.count("crm.lead") == 1 and odoo.count("sale.order") == 1 and odoo.count("res.partner") == 1


def test_crash_between_create_and_save_finds_existing_records():
    """Odoo записала сделку, но воркер упал до сохранения её id: повтор находит её по названию."""
    rid, odoo = make_request(), FakeOdoo()
    run(rid, odoo)
    with SessionLocal() as db:  # «забываем» ID, как будто commit не случился
        r = db.get(WholesaleRequest, rid)
        r.status, r.attempts = "pending", 0
        r.odoo_partner_id = r.odoo_lead_id = r.odoo_order_id = r.odoo_activity_id = None
        for i in r.items:
            i.odoo_product_id = None
        db.commit()
    assert run(rid, odoo).status == "done"
    assert (odoo.count("res.partner"), odoo.count("crm.lead"), odoo.count("sale.order"), odoo.count("mail.activity"), odoo.count("product.product")) == (1, 1, 1, 1, 2)


# --- Недоступная Odoo -----------------------------------------------------------------------------

def test_odoo_unavailable_keeps_request_then_delivers_later():
    rid, odoo = make_request(), FakeOdoo()
    def broken():
        raise ow.TransientError("Odoo недоступна: ConnectionRefusedError")
    out = svc.process(rid, client_factory=broken)
    assert out.status == "retry"
    assert get(rid).status == "pending"  # не потеряна
    make_due(rid)
    assert run(rid, odoo).status == "done"  # Odoo вернулась: заявка доехала


def test_attempts_exhausted_gives_failed_with_message(caplog):
    rid = make_request()
    def broken():
        raise ow.TransientError("Odoo HTTP 503")
    for attempt in range(settings.wholesale_max_attempts):
        make_due(rid)
        out = svc.process(rid, client_factory=broken)
    assert out.status == "failed"
    req = get(rid)
    assert req.status == "failed" and req.attempts == settings.wholesale_max_attempts and "исчерпаны" in req.last_error
    assert any("попытки исчерпаны" in r.message for r in caplog.records)
    make_due(rid)
    assert svc.process(rid, client_factory=broken).status == "skipped"  # больше не пытаемся


def test_disabled_integration_does_not_burn_attempts():
    rid = make_request()
    def off():
        raise ow.OdooDisabled("ODOO_URL не задан")
    out = svc.process(rid, client_factory=off)
    req = get(rid)
    assert out.status == "disabled" and req.status == "pending" and req.attempts == 0


# --- Ошибки данных: не повторять ------------------------------------------------------------------

def test_unknown_sku_fails_immediately_without_retry(monkeypatch):
    monkeypatch.setattr(settings, "wholesale_autocreate_products", False)
    rid, odoo = make_request(), FakeOdoo()
    out = run(rid, odoo)
    req = get(rid)
    assert out.status == "failed" and req.status == "failed" and req.attempts == 1
    assert "не найден в Odoo" in req.last_error
    assert odoo.count("sale.order") == 0  # предложение не создано
    assert req.odoo_lead_id  # а сделка осталась: менеджер её видит


def test_missing_sku_is_data_error():
    rid, odoo = make_request(sku_override=""), FakeOdoo()
    out = run(rid, odoo)
    assert out.status == "failed" and "нет артикула" in get(rid).last_error


def test_unexpected_bug_is_failed_not_retried_blindly():
    rid, odoo = make_request(), FakeOdoo()
    odoo.fail("res.partner", "create", ValueError("баг"))
    assert run(rid, odoo).status == "failed"
    assert "Непредвиденная" in get(rid).last_error


# --- Классификация ошибок транспорта --------------------------------------------------------------

@pytest.mark.parametrize("error,expected", [
    (xmlrpc.client.ProtocolError("u", 429, "Too Many", {}), ow.TransientError),
    (xmlrpc.client.ProtocolError("u", 502, "Bad Gateway", {}), ow.TransientError),
    (xmlrpc.client.ProtocolError("u", 503, "Unavailable", {}), ow.TransientError),
    (xmlrpc.client.ProtocolError("u", 404, "Not Found", {}), ow.PermanentError),
    (xmlrpc.client.ProtocolError("u", 403, "Forbidden", {}), ow.PermanentError),
    (ConnectionRefusedError("refused"), ow.TransientError),
    (socket.timeout("timed out"), ow.TransientError),
    (TimeoutError("t"), ow.TransientError),
    (http.client.RemoteDisconnected("x"), ow.TransientError),
    (xmlrpc.client.Fault(1, "psycopg2.errors.SerializationFailure: could not serialize access"), ow.TransientError),
    (xmlrpc.client.Fault(1, "odoo.exceptions.AccessError: нет прав"), ow.PermanentError),
    (xmlrpc.client.Fault(2, "odoo.exceptions.ValidationError: bad"), ow.PermanentError),
])
def test_error_classification(error, expected):
    def boom():
        raise error
    with pytest.raises(expected):
        ow.OdooClient._guard(boom)


def test_disabled_client_raises_odoo_disabled(monkeypatch):
    monkeypatch.setattr(settings, "odoo_url", "")
    with pytest.raises(ow.OdooDisabled):
        ow.OdooClient()


# --- Параллельный запуск и аренда -----------------------------------------------------------------

def test_second_worker_cannot_take_same_request():
    rid = make_request()
    with SessionLocal() as a, SessionLocal() as b:
        assert svc.claim(a, rid) is not None
        assert svc.claim(b, rid) is None  # processing и аренда не истекла
    assert get(rid).attempts == 1


def test_expired_lease_can_be_taken_over():
    rid = make_request()
    with SessionLocal() as db:
        assert svc.claim(db, rid)
        db.execute(text("UPDATE wholesale_request SET claimed_at = now() - interval '1 hour' WHERE id = :i"), {"i": rid})
        db.commit()
        assert svc.claim(db, rid) is not None  # воркер умер: заявку взял другой
    assert get(rid).attempts == 2


def test_concurrent_processing_creates_single_lead():
    """Два воркера одновременно: Odoo получает ровно одну сделку."""
    import threading

    rid, odoo = make_request(), FakeOdoo()
    results = []
    threads = [threading.Thread(target=lambda: results.append(run(rid, odoo).status)) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results).count("done") == 1 and odoo.count("crm.lead") == 1 and odoo.count("sale.order") == 1


# --- Beat: зависшие заявки ------------------------------------------------------------------------

def test_sweeper_finds_stale_pending_and_stuck_processing_only():
    fresh, stale, stuck, done_id = make_request(), make_request(), make_request(), make_request()
    with SessionLocal() as db:
        db.execute(text("UPDATE wholesale_request SET next_attempt_at = now() - interval '5 minutes' WHERE id = :i"), {"i": stale})
        db.execute(text("UPDATE wholesale_request SET status='processing', claimed_at = now() - interval '1 hour' WHERE id = :i"), {"i": stuck})
        db.execute(text("UPDATE wholesale_request SET status='done' WHERE id = :i"), {"i": done_id})
        db.commit()
        assert svc.due_request_ids(db) == [stale, stuck]  # свежая не нужна (воркер ещё мог не успеть), done и подавно


def test_sweeper_fails_request_that_keeps_killing_workers():
    rid = make_request()
    with SessionLocal() as db:
        db.execute(text("UPDATE wholesale_request SET status='processing', attempts = :a, claimed_at = now() - interval '1 hour' WHERE id = :i"),
                   {"a": settings.wholesale_max_attempts, "i": rid})
        db.commit()
        assert svc.due_request_ids(db) == []
    assert get(rid).status == "failed"


def test_requeue_task_enqueues_due_requests(monkeypatch):
    from unittest.mock import MagicMock

    from app.worker import tasks

    rid = make_request()
    with SessionLocal() as db:
        db.execute(text("UPDATE wholesale_request SET next_attempt_at = now() - interval '5 minutes'"))
        db.commit()
    delay = MagicMock()
    monkeypatch.setattr(tasks.send_to_odoo, "delay", delay)
    assert tasks.requeue_stuck() == 1
    delay.assert_called_once_with(rid)


def test_task_schedules_retry_with_countdown(monkeypatch):
    from unittest.mock import MagicMock

    from app.worker import tasks

    rid = make_request()
    monkeypatch.setattr(svc, "process", lambda _id: svc.Outcome("retry", 42.0))
    apply = MagicMock()
    monkeypatch.setattr(tasks.send_to_odoo, "apply_async", apply)
    assert tasks.send_to_odoo.run(rid) == "retry"
    apply.assert_called_once_with(args=[rid], countdown=42.0)


def test_celery_is_configured_for_reliability():
    from app.worker.celery_app import celery_app

    assert celery_app.conf.task_acks_late is True and celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.tasks["wholesale.send_to_odoo"].acks_late is True
    assert "wholesale.requeue_stuck" in {e["task"] for e in celery_app.conf.beat_schedule.values()}


# --- Пауза между повторами ------------------------------------------------------------------------

def test_backoff_grows_has_jitter_and_cap():
    base, cap = settings.wholesale_backoff_base_seconds, settings.wholesale_backoff_cap_seconds
    for attempt in range(1, 5):
        samples = [svc.backoff_delay(attempt) for _ in range(200)]
        nominal = base * 2 ** (attempt - 1)
        assert all(0.5 * nominal <= s <= min(cap, 1.5 * nominal) for s in samples)
        assert len(set(samples)) > 1  # jitter: паузы не одинаковые
    assert max(svc.backoff_delay(30) for _ in range(50)) <= cap
