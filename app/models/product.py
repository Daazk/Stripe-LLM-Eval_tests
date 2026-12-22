from sqlalchemy import Boolean, Integer, String, Text, false, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Category(Base):
    """Раздел каталога: название, слоган и описание для страниц и главной."""

    __tablename__ = "category"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50), unique=True)
    slug: Mapped[str] = mapped_column(String(60), unique=True)
    tagline: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    icon: Mapped[str] = mapped_column(String(30), default="gift")
    sort_order: Mapped[int] = mapped_column(Integer, default=100)


class Product(Base):
    __tablename__ = "product"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    # Артикул. Совпадает с default_code товара в Odoo; по нему оптовая заявка находит товар в Sales
    sku: Mapped[str | None] = mapped_column(String(40), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    price_cents: Mapped[int]
    category: Mapped[str] = mapped_column(String(50), default="Прочее", server_default="Прочее")
    # Скрытый товар не виден в каталоге, поиске и ассистенту, но остаётся в старых заказах
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    featured: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    icon: Mapped[str] = mapped_column(String(30), default="gift", server_default="gift")
    hue: Mapped[int] = mapped_column(Integer, default=160, server_default="160")
    specs: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
