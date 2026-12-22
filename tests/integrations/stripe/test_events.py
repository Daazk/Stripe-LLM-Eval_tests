"""Статус заказа по событиям Stripe: идемпотентность, проверка суммы, порядок событий."""

import pytest

from app.core.database import SessionLocal
from app.integrations.stripe.events import apply_checkout_event
from tests.fakes.auth import make_user
from tests.fakes.orders import get_order, make_order


def session_for(order_id, **over):
    order = get_order(order_id)
    s = {"id": order.stripe_session_id or "cs_x", "payment_status": "paid", "amount_total": order.amount_cents,
         "currency": order.currency, "payment_intent": "pi_1", "client_reference_id": str(order.id)}
    s.update(over)
    return s


def apply(event, session):
    with SessionLocal() as db:
        return apply_checkout_event(db, event, session)


@pytest.fixture
def order_id():
    uid, _ = make_user()
    return make_order(uid)


def test_completed_and_paid_marks_order_paid(order_id):
    paid = apply("checkout.session.completed", session_for(order_id))
    assert paid is not None and paid.id == order_id
    o = get_order(order_id)
    assert o.status == "paid" and o.paid_at is not None and o.stripe_payment_intent_id == "pi_1"


def test_completed_but_unpaid_stays_pending(order_id):
    assert apply("checkout.session.completed", session_for(order_id, payment_status="unpaid")) is None
    assert get_order(order_id).status == "pending"


@pytest.mark.parametrize("field,value", [("amount_total", 1), ("currency", "eur")])
def test_mismatching_amount_or_currency_is_not_paid(order_id, field, value):
    assert apply("checkout.session.completed", session_for(order_id, **{field: value})) is None
    assert get_order(order_id).status == "pending"


def test_repeated_event_is_idempotent(order_id):
    assert apply("checkout.session.completed", session_for(order_id)) is not None
    assert apply("checkout.session.completed", session_for(order_id)) is None  # второй раз заказ уже не «стал» оплаченным
    assert get_order(order_id).status == "paid"


def test_async_payment_succeeded_pays(order_id):
    assert apply("checkout.session.async_payment_succeeded", session_for(order_id)) is not None
    assert get_order(order_id).status == "paid"


def test_async_payment_failed(order_id):
    assert apply("checkout.session.async_payment_failed", session_for(order_id)) is None
    assert get_order(order_id).status == "failed"


def test_expired_only_changes_pending(order_id):
    apply("checkout.session.expired", session_for(order_id))
    assert get_order(order_id).status == "expired"


def test_late_expired_does_not_undo_payment(order_id):
    apply("checkout.session.completed", session_for(order_id))
    apply("checkout.session.expired", session_for(order_id))
    assert get_order(order_id).status == "paid"


def test_unknown_session_is_ignored():
    assert apply("checkout.session.completed", {"id": "cs_nope", "payment_status": "paid"}) is None


def test_fallback_lookup_by_client_reference_id():
    uid, _ = make_user()
    oid = make_order(uid, session_id=None)  # id сессии не успел сохраниться
    paid = apply("checkout.session.completed", session_for(oid, id="cs_new"))
    assert paid is not None
    o = get_order(oid)
    assert o.status == "paid" and o.stripe_session_id == "cs_new"


def test_fallback_does_not_hijack_order_with_other_session():
    uid, _ = make_user()
    oid = make_order(uid, session_id="cs_real")
    assert apply("checkout.session.completed", session_for(oid, id="cs_attacker")) is None
    assert get_order(oid).status == "pending"
