"""Изменение статуса заказа по данным от Stripe."""

import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Order

log = logging.getLogger("uvicorn.error")


def find_order_for_session(db: Session, session: dict) -> Order | None:
    # FOR UPDATE блокирует строку: два одновременных webhook не обработают заказ дважды
    query = select(Order).with_for_update(of=Order)

    order = db.scalar(query.where(Order.stripe_session_id == session["id"]))
    if order:
        return order

    # Запасной путь: id сессии не успел сохраниться, ищем по client_reference_id
    ref = session.get("client_reference_id") or ""
    if not ref.isdigit():
        return None
    return db.scalar(query.where(Order.id == int(ref), Order.stripe_session_id.is_(None)))


def apply_checkout_event(db: Session, event_type: str, session: dict) -> Order | None:
    """Идемпотентна: Stripe может прислать одно событие несколько раз и не по порядку.

    Возвращает заказ, только если он ЭТИМ вызовом стал оплаченным (для передачи в CRM), иначе None."""
    order = find_order_for_session(db, session)
    if order is None:
        log.warning("Stripe %s: заказ для сессии %s не найден", event_type, session["id"])
        return None

    if order.status == "paid":
        return None  # уже оплачен, повторное или запоздавшее событие ничего не меняет

    if event_type in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        # completed ещё не значит "деньги получены": у отложенных способов будет unpaid
        if session.get("payment_status") != "paid":
            return None
        if session.get("amount_total") != order.amount_cents or session.get("currency") != order.currency:
            log.error("Заказ %s: сумма или валюта в Stripe не совпадает с заказом", order.id)
            return None
        order.status = "paid"
        order.paid_at = func.now()
        order.stripe_session_id = session["id"]
        order.stripe_payment_intent_id = session.get("payment_intent")

    elif event_type == "checkout.session.async_payment_failed":
        order.status = "failed"

    elif event_type == "checkout.session.expired" and order.status == "pending":
        order.status = "expired"

    db.commit()
    log.info("Заказ %s -> %s (%s)", order.id, order.status, event_type)
    return order if order.status == "paid" else None
