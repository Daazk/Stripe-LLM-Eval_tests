"""Действия администратора. Здесь живёт генерация описаний товаров через LLM."""

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_async_db, get_db
from app.core.deps import require_admin, require_admin_async
from app.routers.llm_errors import llm_http_errors
from app.services.llm import PROMPT_VERSION, DescriptionDraft, generate_description
from app.models import Product, User
from app.core.ratelimit import SlidingWindowLimiter
from app.schemas import ProductOut

log = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api/admin", tags=["admin"])

# Каждый вызов LLM стоит денег: ограничиваем число запросов на одного администратора
llm_limiter = SlidingWindowLimiter("admin_llm", limit=settings.llm_requests_per_hour, window_seconds=3600)


class DraftRequest(BaseModel):
    hints: str = Field(default="", max_length=500, description="Пожелания редактора, например: упор на подарок")


class ProductDescriptionUpdate(BaseModel):
    description: str = Field(min_length=1, max_length=2000)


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


@router.patch("/products/{product_id}", response_model=ProductOut)
def update_description(
    product_id: int,
    data: ProductDescriptionUpdate,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Сохраняет описание, которое администратор одобрил (в том числе черновик от LLM)."""
    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(404, "Товар не найден")
    product.description = data.description.strip()
    db.commit()
    return ProductOut.model_validate(product).model_copy(update={"currency": settings.currency})
