"""Каталог товаров. Открыт всем."""

import math
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models import Category, Product
from app.schemas import CategoryOut, ProductOut, ProductPage

router = APIRouter(prefix="/api", tags=["products"])

SORTS = {
    "popular": (Product.featured.desc(), Product.id),
    "price_asc": (Product.price_cents, Product.id),
    "price_desc": (Product.price_cents.desc(), Product.id),
    "name": (Product.name, Product.id),
}


def to_out(p: Product) -> ProductOut:
    return ProductOut.model_validate(p).model_copy(update={"currency": settings.currency})


@router.get("/products", response_model=ProductPage)
def list_products(
    category: str | None = Query(default=None, max_length=50, description="Только эта категория"),
    q: str | None = Query(default=None, max_length=100, description="Поиск по названию и описанию"),
    sort: Literal["popular", "price_asc", "price_desc", "name"] = "popular",
    featured: bool = Query(default=False, description="Только «Выбор магазина»"),
    page: int = Query(default=1, ge=1, le=100_000),
    # Верхняя граница размера страницы: иначе ?page_size=1000000 снова вернул бы весь каталог разом
    page_size: int = Query(default=12, ge=1, le=50),
    db: Session = Depends(get_db),
):
    query = select(Product).where(Product.is_active)
    if category:
        query = query.where(Product.category == category)
    if featured:
        query = query.where(Product.featured)
    if q:
        # autoescape: символы % и _ в запросе ищутся как обычные, а не как шаблон
        query = query.where(Product.name.icontains(q, autoescape=True) | Product.description.icontains(q, autoescape=True))

    total = db.scalar(select(func.count()).select_from(query.subquery()))
    pages = max(1, math.ceil(total / page_size))
    # Страница за пределами диапазона (например, после фильтра) даёт последнюю, а не пустой список
    page = min(page, pages)
    products = db.scalars(query.order_by(*SORTS[sort]).offset((page - 1) * page_size).limit(page_size))
    return ProductPage(items=[to_out(p) for p in products], total=total, page=page, pages=pages)


@router.get("/products/{product_id}", response_model=ProductOut)
def get_product(product_id: int, db: Session = Depends(get_db)):
    product = db.get(Product, product_id)
    if not product or not product.is_active:
        raise HTTPException(404, "Товар не найден")
    return to_out(product)


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(db: Session = Depends(get_db)):
    """Категории с числом товаров, описанием и слоганом: из них строятся вкладки и карточки разделов."""
    counts = dict(db.execute(select(Product.category, func.count()).where(Product.is_active).group_by(Product.category)).all())
    known = {c.name: c for c in db.scalars(select(Category).order_by(Category.sort_order, Category.name))}
    out = [
        CategoryOut(name=c.name, count=counts.get(c.name, 0), slug=c.slug, tagline=c.tagline, description=c.description, icon=c.icon)
        for c in known.values()
        if counts.get(c.name)
    ]
    # Категория без записи в таблице category (добавили товар вручную) всё равно показывается
    out += [CategoryOut(name=n, count=c) for n, c in sorted(counts.items()) if n not in known]
    return out
