import re

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.core.config import settings

PHONE_RE = re.compile(r"^\+?[0-9][0-9 ()\-]{4,28}[0-9]$")


class WholesaleItemIn(BaseModel):
    # Цену и название от клиента НЕ принимаем: только id и количество, остальное сервер берёт из базы
    product_id: int = Field(ge=1)
    quantity: int = Field(ge=1, le=settings.wholesale_max_line_quantity)


class WholesaleCreate(BaseModel):
    idempotency_key: str = Field(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(max_length=100)
    company: str = Field(default="", max_length=150)
    email: EmailStr
    phone: str = Field(max_length=30)
    comment: str = Field(default="", max_length=2000)
    consent: bool
    items: list[WholesaleItemIn] = Field(min_length=1, max_length=settings.wholesale_max_lines)
    # Ловушка для ботов: человек это поле не видит и не заполняет
    website: str = Field(default="", max_length=200)

    @field_validator("name", "company", "comment", "phone", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        if not v:
            raise ValueError("Укажите имя")
        return v

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        if not PHONE_RE.match(v):
            raise ValueError("Укажите телефон в формате +7 900 123-45-67")
        return v

    @field_validator("consent")
    @classmethod
    def _consent(cls, v: bool) -> bool:
        if v is not True:
            raise ValueError("Нужно согласие на обработку персональных данных")
        return v


class WholesaleOut(BaseModel):
    id: int
    number: str
    status: str
    duplicate: bool = False  # True: это повтор уже принятой заявки, новая не создавалась


class WholesaleConfigOut(BaseModel):
    min_total_quantity: int
    max_line_quantity: int
    max_lines: int


class WholesaleAdminOut(BaseModel):
    id: int
    number: str
    status: str
    attempts: int
    last_error: str | None
    email: str
    total_cents: int
    odoo_partner_id: int | None
    odoo_lead_id: int | None
    odoo_order_id: int | None
    odoo_activity_id: int | None
