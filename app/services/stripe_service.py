"""Все исходящие запросы к Stripe API: создание Checkout Session."""

import stripe

from app.core.config import settings
from app.models import Order


class StripeNotConfigured(RuntimeError):
    pass


def get_client() -> stripe.StripeClient:
    key = settings.stripe_secret_key
    if not key.startswith(("sk_test_", "rk_test_")) or key.endswith("replace_me"):
        # Учебный проект: специально не даём запустить его с боевым (live) ключом
        raise StripeNotConfigured("Впишите тестовый ключ STRIPE_SECRET_KEY (sk_test_...) в .env")
    return stripe.StripeClient(key, max_network_retries=2)


def retrieve_checkout_session(session_id: str):
    """Актуальное состояние сессии: open, complete или expired."""
    return get_client().v1.checkout.sessions.retrieve(session_id)


def create_checkout_session(order: Order, customer_email: str):
    """Создаёт платёжную страницу на стороне Stripe для конкретного заказа."""
    client = get_client()
    # При повторной оплате в ключ входит id старой сессии, иначе Stripe вернул бы её же
    previous = order.stripe_session_id or "first"
    order_ref = str(order.id)

    return client.v1.checkout.sessions.create(
        params={
            # payment = разовый платёж (для подписок было бы subscription)
            "mode": "payment",
            # Одна строка Stripe на каждую позицию заказа. price_data: цену передаём "на лету" из нашей БД
            "line_items": [
                {
                    "price_data": {
                        "currency": order.currency,
                        "unit_amount": item.unit_price_cents,
                        "product_data": {"name": item.product.name},
                    },
                    "quantity": item.quantity,
                }
                for item in order.items
            ],
            "customer_email": customer_email,
            # Связь "сессия Stripe <-> наш заказ"
            "client_reference_id": order_ref,
            "metadata": {"order_id": order_ref},
            "payment_intent_data": {"metadata": {"order_id": order_ref}},
            # {CHECKOUT_SESSION_ID} Stripe сам заменит на id сессии
            "success_url": f"{settings.base_url}/success?session_id={{CHECKOUT_SESSION_ID}}",
            "cancel_url": f"{settings.base_url}/cancel",
            # payment_method_types не указываем: способы оплаты включаются в Dashboard
        },
        # Защита от дублей: повтор запроса с тем же ключом не создаст вторую сессию.
        # Время создания в ключе нужно, чтобы после пересоздания БД ключи не повторялись.
        options={"idempotency_key": f"order-{order.id}-{order.created_at.timestamp()}-{previous}"},
    )
