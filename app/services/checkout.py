"""Оплата: создание заказа и платёжной страницы Stripe, повторная оплата ожидающего заказа.

Бизнес-логика вынесена из HTTP-слоя (app/api/checkout.py, app/api/cart.py). Ошибки по-прежнему отдаются
как HTTPException, чтобы ответы API не изменились.
"""

import logging

import stripe
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.integrations.stripe.client import (
    StripeNotConfigured,
    create_checkout_session,
    retrieve_checkout_session,
)
from app.integrations.stripe.events import apply_checkout_event
from app.models import Order, OrderItem, Product, User
from app.schemas import CheckoutOut

log = logging.getLogger("uvicorn.error")


def start_checkout(db: Session, user: User, lines: list[tuple[Product, int]]) -> CheckoutOut:
    """Создаёт заказ из позиций (товар, количество) и платёжную страницу Stripe. Общая часть «Купить сразу» и корзины."""
    # 1. Сначала сохраняем заказ в статусе pending. Цены берём из базы, а не от клиента
    order = Order(
        user_id=user.id,
        amount_cents=sum(p.price_cents * qty for p, qty in lines),
        currency=settings.currency.lower(),
        items=[OrderItem(product_id=p.id, quantity=qty, unit_price_cents=p.price_cents) for p, qty in lines],
    )
    db.add(order)
    db.commit()
    db.refresh(order, ["created_at"])

    # 2. Затем просим Stripe создать страницу оплаты
    try:
        session = create_checkout_session(order, user.email)
    except StripeNotConfigured as e:
        order.status = "failed"
        db.commit()
        raise HTTPException(500, str(e))
    except stripe.StripeError as e:
        order.status = "failed"
        db.commit()
        log.error("Ошибка Stripe для заказа %s: %s", order.id, e)
        raise HTTPException(502, "Stripe не смог создать оплату, подробности в логе сервера")

    # 3. Запоминаем id сессии и отдаём фронтенду ссылку
    order.stripe_session_id = session.id
    db.commit()
    return CheckoutOut(order_id=order.id, checkout_url=session.url)


def repay_pending_order(db: Session, user: User, order_id: int) -> CheckoutOut:
    """Повторный переход к оплате заказа, оставшегося в статусе pending."""
    # FOR UPDATE: два быстрых клика не создадут две сессии на один заказ
    order = db.scalar(
        select(Order).where(Order.id == order_id, Order.user_id == user.id).with_for_update(of=Order)
    )
    if not order:
        raise HTTPException(404, "Заказ не найден")
    if order.status != "pending":
        raise HTTPException(409, "Этот заказ уже нельзя оплатить, обновите список")

    try:
        session = retrieve_checkout_session(order.stripe_session_id) if order.stripe_session_id else None

        # Покупатель уже прошёл оплату, но заказ ещё pending (webhook не дошёл или деньги в пути).
        # Новую сессию создавать нельзя: получится двойное списание.
        if session and session.status == "complete":
            apply_checkout_event(db, "checkout.session.completed", session.to_dict())
            raise HTTPException(409, "Оплата по этому заказу уже отправлена, обновите список")

        # open: старая страница оплаты ещё действует. Иначе (истекла или не создана) делаем новую.
        if not session or session.status != "open":
            session = create_checkout_session(order, order.user.email)
            order.stripe_session_id = session.id
            db.commit()
    except StripeNotConfigured as e:
        raise HTTPException(500, str(e))
    except stripe.StripeError as e:
        # Статус не меняем: попробовать оплатить можно будет ещё раз
        log.error("Ошибка Stripe для заказа %s: %s", order.id, e)
        raise HTTPException(502, "Stripe не смог открыть оплату, подробности в логе сервера")

    return CheckoutOut(order_id=order.id, checkout_url=session.url)
