"""Создание оплаты: HTTP-слой. Логика в app/services/checkout.py."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models import Product, User
from app.schemas import CheckoutCreate, CheckoutOut
from app.services.checkout import repay_pending_order, start_checkout

router = APIRouter(prefix="/api", tags=["checkout"])


@router.post("/checkout", response_model=CheckoutOut)
def checkout(data: CheckoutCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """«Купить сразу»: один товар в обход корзины. Пользователь берётся из сессии, а не из тела запроса."""
    product = db.get(Product, data.product_id)
    if not product or not product.is_active:
        raise HTTPException(404, "Товар не найден")
    return start_checkout(db, user, [(product, data.quantity)])


@router.post("/orders/{order_id}/pay", response_model=CheckoutOut)
def pay_pending_order(order_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Повторный переход к оплате заказа, оставшегося в статусе pending."""
    return repay_pending_order(db, user, order_id)
