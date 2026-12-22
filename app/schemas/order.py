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


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    product_id: int
    product_name: str
    quantity: int
    unit_price_cents: int


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    items: list[OrderItemOut]
    amount_cents: int
    currency: str
    status: str
    created_at: datetime
    paid_at: datetime | None


class CartAdd(BaseModel):
    product_id: int
    quantity: int = Field(default=1, ge=1, le=10)


class CartSet(BaseModel):
    quantity: int = Field(ge=1, le=10)


class CartLineOut(BaseModel):
    product_id: int
    name: str
    category: str
    icon: str
    hue: int
    unit_price_cents: int
    quantity: int
    line_total_cents: int


class CartOut(BaseModel):
    items: list[CartLineOut]
    count: int  # штук всего
    total_cents: int
    currency: str
