from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class CheckoutCreate(BaseModel):
    # Цену от клиента НЕ принимаем: её можно подделать. Берём из базы.
    # user_id тоже нет: пользователя определяет сессия.
    product_id: int
    quantity: int = Field(default=1, ge=1, le=10)


class CheckoutOut(BaseModel):
    order_id: int
    checkout_url: str


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_name: str
    quantity: int
    amount_cents: int
    currency: str
    status: str
    created_at: datetime
    paid_at: datetime | None
