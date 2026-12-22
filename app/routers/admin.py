"""Действия администратора. Здесь живёт генерация описаний товаров через LLM."""

import logging
import math
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_async_db, get_db
from app.core.deps import require_admin, require_admin_async
from app.routers.llm_errors import llm_http_errors
from app.llm.client import PROMPT_VERSION, DescriptionDraft, generate_description
from app.models import Category, Product, User
from app.services.ratelimit import SlidingWindowLimiter
from app.schemas import AdminProductOut, AdminProductPage, ProductUpdate, CategoryCreate, CategoryOut, ProductCreate, ProductOut

log = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api/admin", tags=["admin"])

# Каждый вызов LLM стоит денег: ограничиваем число запросов на одного администратора
llm_limiter = SlidingWindowLimiter("admin_llm", limit=settings.llm_requests_per_hour, window_seconds=3600)


class DraftRequest(BaseModel):
    hints: str = Field(default="", max_length=500, description="Пожелания редактора, например: упор на подарок")


@router.post("/products/{product_id}/description-draft", response_model=DescriptionDraft)
async def description_draft(
    product_id: int,
    data: DraftRequest,
    admin: User = Depends(require_admin_async),
    db: AsyncSession = Depends(get_async_db),
):
    """Предлагает черновик описания. В базу ничего не пишет: человек проверяет текст и сохраняет сам."""
    product = await db.get(Product, product_id)
    if not product:
        raise HTTPException(404, "Товар не найден")
    if not await llm_limiter.ahit(f"user:{admin.id}"):
        raise HTTPException(429, "Лимит запросов к LLM исчерпан, попробуйте позже")

    # Данные товара прочитаны: соединение с БД не держим, пока модель думает
    name, description, product_id_ = product.name, product.description, product.id
    await db.close()

    with llm_http_errors():
        return await generate_description(
            name,
            description,
            data.hints,
            # Метаданные трейса в LangSmith: по ним потом фильтруем и группируем.
            # Кладём только id: email и имена в сторонний сервис не отправляем.
            langsmith_extra={
                "metadata": {
                    "user_id": admin.id,
                    "product_id": product_id_,
                    "prompt_version": PROMPT_VERSION,
                    "model": settings.llm_model,
                }
            },
        )


def admin_out(p: Product) -> AdminProductOut:
    return AdminProductOut.model_validate(p).model_copy(update={"currency": settings.currency})


@router.get("/products", response_model=AdminProductPage)
def admin_products(
    category: str | None = Query(default=None, max_length=50),
    q: str | None = Query(default=None, max_length=100),
    page: int = Query(default=1, ge=1, le=100_000),
    page_size: int = Query(default=50, ge=1, le=50),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Все товары, в том числе скрытые (на витрине их нет, поэтому вернуть их можно только отсюда)."""
    query = select(Product)
    if category:
        query = query.where(Product.category == category)
    if q:
        query = query.where(Product.name.icontains(q, autoescape=True) | Product.description.icontains(q, autoescape=True))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    pages = max(1, math.ceil(total / page_size))
    page = min(page, pages)
    items = db.scalars(query.order_by(Product.name, Product.id).offset((page - 1) * page_size).limit(page_size))
    return AdminProductPage(items=[admin_out(p) for p in items], total=total, page=page, pages=pages)


@router.patch("/products/{product_id}", response_model=AdminProductOut)
def update_product(
    product_id: int,
    data: ProductUpdate,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Правит товар. Цены в уже оформленных заказах не меняются: позиция заказа хранит цену на момент покупки."""
    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(404, "Товар не найден")
    changes = data.model_dump(exclude_unset=True)

    if "name" in changes:
        name = changes["name"].strip()
        if not name:
            raise HTTPException(422, "Название не может быть пустым")
        clash = db.scalar(select(Product.id).where(func.lower(Product.name) == name.lower(), Product.id != product.id))
        if clash:
            raise HTTPException(409, "Товар с таким названием уже есть")
        changes["name"] = name
    if "category" in changes and not db.scalar(select(Category.id).where(Category.name == changes["category"])):
        raise HTTPException(404, "Категория не найдена")
    if "description" in changes:
        changes["description"] = changes["description"].strip()
    # None для обязательных полей (прислали null) пропускаем: колонки не допускают NULL
    for field, value in changes.items():
        if value is not None:
            setattr(product, field, value)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Товар с таким названием уже есть")
    log.info("Товар %s изменён: %s", product.id, ", ".join(changes))
    return admin_out(product)


# --- Категории каталога ---

_TRANSLIT = dict(zip(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u", "f",
     "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"],
))


def make_slug(name: str) -> str:
    """«Наборы для дома» -> «nabory-dlya-doma»: латиница, цифры и дефисы."""
    out = "".join(_TRANSLIT.get(ch, ch) for ch in name.lower())
    return re.sub(r"[^a-z0-9]+", "-", out).strip("-")[:60]


@router.get("/categories", response_model=list[CategoryOut])
def admin_categories(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Все категории, в том числе пустые (витрина пустые не показывает)."""
    counts = dict(db.execute(select(Product.category, func.count()).group_by(Product.category)).all())
    return [
        CategoryOut(name=c.name, count=counts.get(c.name, 0), slug=c.slug, tagline=c.tagline,
                    description=c.description, icon=c.icon)
        for c in db.scalars(select(Category).order_by(Category.sort_order, Category.name))
    ]


@router.post("/categories", response_model=CategoryOut, status_code=201)
def create_category(data: CategoryCreate, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    name = data.name.strip()
    slug = make_slug(name)
    if not name or not slug:
        raise HTTPException(422, "Название должно содержать буквы или цифры")
    # Без учёта регистра: «Книги» и «книги» это одна категория
    if db.scalar(select(Category.id).where(func.lower(Category.name) == name.lower())):
        raise HTTPException(409, "Категория с таким названием уже есть")
    last = db.scalar(select(func.max(Category.sort_order))) or 0
    category = Category(name=name, slug=slug, tagline=data.tagline.strip(), description=data.description.strip(),
                        icon=data.icon, sort_order=last + 10)
    db.add(category)
    try:
        db.commit()
    except IntegrityError:  # одновременное создание или совпавший slug («A b» и «A-b»)
        db.rollback()
        raise HTTPException(409, "Категория с таким названием или адресом уже есть")
    log.info("Создана категория %r (slug %s)", name, slug)
    return CategoryOut(name=name, count=0, slug=slug, tagline=category.tagline, description=category.description, icon=category.icon)


@router.post("/products", response_model=ProductOut, status_code=201)
def create_product(data: ProductCreate, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Добавляет товар в существующую категорию. Сразу виден на витрине."""
    name = data.name.strip()
    if not name:
        raise HTTPException(422, "Название не может быть пустым")
    if not db.scalar(select(Category.id).where(Category.name == data.category)):
        raise HTTPException(404, "Категория не найдена")
    if db.scalar(select(Product.id).where(func.lower(Product.name) == name.lower())):
        raise HTTPException(409, "Товар с таким названием уже есть")
    product = Product(name=name, description=data.description.strip(), price_cents=data.price_cents,
                      category=data.category, icon=data.icon, hue=data.hue, featured=data.featured, specs=[])
    db.add(product)
    try:
        db.commit()
    except IntegrityError:  # одновременное создание двух товаров с одним названием
        db.rollback()
        raise HTTPException(409, "Товар с таким названием уже есть")
    log.info("Создан товар %r в категории %r", name, data.category)
    return ProductOut.model_validate(product).model_copy(update={"currency": settings.currency})
