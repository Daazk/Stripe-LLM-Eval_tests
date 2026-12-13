"""Каталог товаров. Открыт всем."""

import math

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models import Product
from app.schemas import CategoryOut, ProductOut, ProductPage

router = APIRouter(prefix="/api", tags=["products"])


@router.get("/products", response_model=ProductPage)
def list_products(
    category: str | None = Query(default=None, max_length=50, description="Только эта категория"),
    q: str | None = Query(default=None, max_length=100, description="Поиск по названию и описанию"),
    page: int = Query(default=1, ge=1, le=100_000),
    # Верхняя граница размера страницы: иначе ?page_size=1000000 снова вернул бы весь каталог разом
    page_size: int = Query(default=12, ge=1, le=50),
    db: Session = Depends(get_db),
):
    query = select(Product)
    if category:
        query = query.where(Product.category == category)
    if q:
        # autoescape: символы % и _ в запросе ищутся как обычные, а не как шаблон
        query = query.where(Product.name.icontains(q, autoescape=True) | Product.description.icontains(q, autoescape=True))

    total = db.scalar(select(func.count()).select_from(query.subquery()))
    pages = max(1, math.ceil(total / page_size))
    # Страница за пределами диапазона (например, после фильтра) даёт последнюю, а не пустой список
    page = min(page, pages)
    products = db.scalars(query.order_by(Product.id).offset((page - 1) * page_size).limit(page_size))
    items = [ProductOut.model_validate(p).model_copy(update={"currency": settings.currency}) for p in products]
    return ProductPage(items=items, total=total, page=page, pages=pages)


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(db: Session = Depends(get_db)):
    """Категории с числом товаров: из них строятся вкладки в каталоге."""
    rows = db.execute(select(Product.category, func.count()).group_by(Product.category).order_by(Product.category))
    return [CategoryOut(name=name, count=count) for name, count in rows]
