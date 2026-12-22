"""Приём webhook от Stripe. Статус заказа меняется только здесь."""

import logging

import stripe
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.integrations.odoo import crm
from app.integrations.stripe.events import apply_checkout_event

log = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api", tags=["webhooks"])

HANDLED_EVENTS = {
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "checkout.session.async_payment_failed",
    "checkout.session.expired",
}


async def raw_body(request: Request) -> bytes:
    # Подпись считается по "сырым" байтам. Разобранный и заново собранный JSON её сломает.
    return await request.body()


@router.post("/stripe/webhook")
def stripe_webhook(
    background: BackgroundTasks,
    payload: bytes = Depends(raw_body),
    stripe_signature: str = Header(default=""),
    db: Session = Depends(get_db),
):
    secret = settings.stripe_webhook_secret
    if not secret.startswith("whsec_") or secret.endswith("replace_me"):
        log.error("STRIPE_WEBHOOK_SECRET не задан в .env")
        raise HTTPException(500, "Webhook не настроен")

    # Проверка подписи: без неё любой мог бы прислать "заказ оплачен"
    try:
        event = stripe.Webhook.construct_event(payload, stripe_signature, secret)
    except (ValueError, stripe.SignatureVerificationError):
        raise HTTPException(400, "Неверная подпись или тело запроса")

    if event.type in HANDLED_EVENTS:
        # to_dict(): в новых версиях stripe-python у объектов нет метода .get()
        paid = apply_checkout_event(db, event.type, event.data.object.to_dict())
        if paid:
            # После ответа Stripe: медленная или упавшая Odoo не заставит Stripe повторять доставку
            background.add_task(
                crm.sync_paid_order, paid.id, paid.user.email, paid.user.name, paid.amount_cents,
                [f"{i.product_name} × {i.quantity}" for i in paid.items],
            )

    # 2xx = "получил". При ошибке (5xx) Stripe повторит доставку позже
    return {"received": True}
