from app.core.database import SessionLocal
from sqlalchemy import select

from app.models import Order, OrderItem, Product


def make_order(user_id: int, qty: int = 2, status: str = "pending", session_id: str | None = "cs_test_1", product_index: int = 0) -> int:
    """Заказ из одной позиции прямо в БД. Возвращает id."""
    with SessionLocal() as db:
        product = list(db.scalars(select(Product).order_by(Product.id).limit(product_index + 1)))[product_index]
        order = Order(
            user_id=user_id, amount_cents=product.price_cents * qty, currency="usd", status=status, stripe_session_id=session_id,
            items=[OrderItem(product_id=product.id, quantity=qty, unit_price_cents=product.price_cents)],
        )
        db.add(order)
        db.commit()
        return order.id


def get_order(order_id: int) -> Order:
    with SessionLocal() as db:
        return db.get(Order, order_id)
