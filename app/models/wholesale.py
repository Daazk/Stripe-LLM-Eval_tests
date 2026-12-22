from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.product import Product

# Статусы заявки. pending: ждёт отправки (или повтора); processing: её взял воркер; done: всё в Odoo; failed: сдались
PENDING, PROCESSING, DONE, FAILED = "pending", "processing", "done", "failed"


class WholesaleRequestItem(Base):
    """Строка заявки. Название, артикул и цена зафиксированы на момент заявки (берутся из нашей БД, не от клиента)."""

    __tablename__ = "wholesale_request_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("wholesale_request.id", ondelete="CASCADE"))
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id"))
    sku: Mapped[str | None] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(200))
    quantity: Mapped[int]
    unit_price_cents: Mapped[int]
    odoo_product_id: Mapped[int | None]  # product.product в Odoo, сохраняется после шага «найти или создать товар»

    product: Mapped[Product] = relationship(lazy="joined")


class WholesaleRequest(Base):
    __tablename__ = "wholesale_request"

    id: Mapped[int] = mapped_column(primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True)  # из формы: повтор отправки даёт ту же заявку
    fingerprint: Mapped[str] = mapped_column(String(64))  # хеш email + состав: защита от одинаковых заявок подряд
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(100))
    company: Mapped[str] = mapped_column(String(150), default="")
    email: Mapped[str] = mapped_column(String(254))
    phone: Mapped[str] = mapped_column(String(30))
    comment: Mapped[str] = mapped_column(Text, default="")
    consent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    total_quantity: Mapped[int]
    total_cents: Mapped[int]
    currency: Mapped[str] = mapped_column(String(3))

    status: Mapped[str] = mapped_column(String(12), default=PENDING)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)

    # ID в Odoo: заполняются по мере выполнения шагов, повтор продолжает с первого пустого
    odoo_partner_id: Mapped[int | None]
    odoo_lead_id: Mapped[int | None]
    odoo_order_id: Mapped[int | None]
    odoo_activity_id: Mapped[int | None]

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    items: Mapped[list[WholesaleRequestItem]] = relationship(
        lazy="selectin", order_by=WholesaleRequestItem.id, cascade="all, delete-orphan"
    )

    @property
    def number(self) -> str:
        return f"WS-{self.id:05d}"
