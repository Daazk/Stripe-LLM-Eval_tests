"""Корзина пользователя. Хранится на сервере, поэтому одинакова на всех устройствах. Нужен вход."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_user
from app.models import CartItem, Product, User
from app.routers.checkout import start_checkout
from app.schemas import CartAdd, CartLineOut, CartOut, CartSet, CheckoutOut

router = APIRouter(prefix="/api/cart", tags=["cart"])

MAX_LINES = 20  # разных товаров в корзине (потолок, чтобы корзину нельзя было раздуть без предела)


def _lines(db: Session, user: User) -> list[CartItem]:
    """Позиции корзины с действующими товарами. Скрытые из каталога товары в корзине не показываем и не оплачиваем."""
    rows = db.scalars(
        select(CartItem).join(Product).where(CartItem.user_id == user.id, Product.is_active).order_by(CartItem.added_at, CartItem.product_id)
    )
    return list(rows)


def _cart_out(db: Session, user: User) -> CartOut:
    items = [
        CartLineOut(
            product_id=i.product_id, name=i.product.name, category=i.product.category, icon=i.product.icon,
            hue=i.product.hue, unit_price_cents=i.product.price_cents, quantity=i.quantity,
            line_total_cents=i.product.price_cents * i.quantity,
        )
        for i in _lines(db, user)
    ]
    return CartOut(
        items=items, count=sum(i.quantity for i in items),
        total_cents=sum(i.line_total_cents for i in items), currency=settings.currency,
    )


@router.get("", response_model=CartOut)
def get_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _cart_out(db, user)


@router.post("/items", response_model=CartOut)
def add_item(data: CartAdd, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Добавляет товар. Если он уже в корзине, количество складывается (не больше 10)."""
    product = db.get(Product, data.product_id)
    if not product or not product.is_active:
        raise HTTPException(404, "Товар не найден")
    in_cart = db.scalar(select(CartItem.product_id).where(CartItem.user_id == user.id, CartItem.product_id == product.id))
    if in_cart is None and db.scalar(select(func.count()).select_from(CartItem).where(CartItem.user_id == user.id)) >= MAX_LINES:
        raise HTTPException(409, f"В корзине не больше {MAX_LINES} разных товаров")
    stmt = pg_insert(CartItem).values(user_id=user.id, product_id=product.id, quantity=data.quantity)
    # Атомарно: два быстрых нажатия не потеряют добавление
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id", "product_id"],
        set_={"quantity": func.least(10, CartItem.__table__.c.quantity + stmt.excluded.quantity)},
    )
    db.execute(stmt)
    db.commit()
    return _cart_out(db, user)


@router.patch("/items/{product_id}", response_model=CartOut)
def set_quantity(product_id: int, data: CartSet, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    item = db.get(CartItem, (user.id, product_id))
    if not item:
        raise HTTPException(404, "Этого товара нет в корзине")
    item.quantity = data.quantity
    db.commit()
    return _cart_out(db, user)


@router.delete("/items/{product_id}", response_model=CartOut)
def remove_item(product_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.execute(delete(CartItem).where(CartItem.user_id == user.id, CartItem.product_id == product_id))
    db.commit()
    return _cart_out(db, user)


@router.delete("", response_model=CartOut)
def clear_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.execute(delete(CartItem).where(CartItem.user_id == user.id))
    db.commit()
    return _cart_out(db, user)


@router.post("/checkout", response_model=CheckoutOut)
def checkout_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Один заказ и одна оплата на все товары корзины. Корзина очищается, когда Stripe создал страницу оплаты:
    если человек закроет её, заказ останется в «Моих заказах» со статусом «Ожидает оплаты»."""
    items = _lines(db, user)
    if not items:
        raise HTTPException(409, "Корзина пуста")
    out = start_checkout(db, user, [(i.product, i.quantity) for i in items])
    db.execute(delete(CartItem).where(CartItem.user_id == user.id))
    db.commit()
    return out
