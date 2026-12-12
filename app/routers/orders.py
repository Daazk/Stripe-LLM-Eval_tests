"""Заказы текущего пользователя. Чужие заказы недоступны."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user
from app.models import Order, User
from app.schemas import OrderOut

router = APIRouter(prefix="/api", tags=["orders"])


@router.get("/orders", response_model=list[OrderOut])
def list_orders(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    # Только заказы текущего пользователя: чужие по id уже не посмотреть
    return db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.id.desc())).all()


@router.get("/orders/by-session/{session_id}", response_model=OrderOut)
def order_by_session(session_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    # Фильтр по user_id: зная чужой session_id, заказ не получить (для чужого будет 404, а не 403)
    order = db.scalar(select(Order).where(Order.stripe_session_id == session_id, Order.user_id == user.id))
    if not order:
        raise HTTPException(404, "Заказ не найден")
    return order
