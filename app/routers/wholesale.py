"""Оптовые заявки. Оплаты нет: заявка сохраняется у нас, а в Odoo (CRM + предложение) уходит в фоне через Celery."""

import hashlib
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_optional_user, require_admin
from app.services.ratelimit import SlidingWindowLimiter
from app.models import Product, User
from app.models.wholesale import FAILED, WholesaleRequest, WholesaleRequestItem
from app.schemas.wholesale import WholesaleAdminOut, WholesaleConfigOut, WholesaleCreate, WholesaleOut
from app.services.wholesale import reset_for_retry

log = logging.getLogger("uvicorn.error")
router = APIRouter(tags=["wholesale"])

# Лимит по IP: форма открыта и гостям, а каждая заявка создаёт записи в CRM менеджеров
by_ip = SlidingWindowLimiter("wholesale_ip", limit=settings.wholesale_requests_per_hour_per_ip, window_seconds=3600)


def enqueue(request_id: int) -> None:
    """Поставить задачу в Celery. Вызывается ПОСЛЕ коммита заявки. Любой сбой брокера не страшен: заявка уже в БД
    со статусом pending, и её подберёт beat."""
    try:
        from app.tasks.wholesale import send_to_odoo

        send_to_odoo.delay(request_id)
    except Exception as e:
        log.warning("Оптовая заявка %s: не удалось поставить в очередь (%s: %s), её подберёт beat", request_id, type(e).__name__, e)


def _fingerprint(email: str, lines: dict[int, int]) -> str:
    raw = email.lower() + "|" + ",".join(f"{pid}x{qty}" for pid, qty in sorted(lines.items()))
    return hashlib.sha256(raw.encode()).hexdigest()


def _out(req: WholesaleRequest, duplicate: bool = False) -> WholesaleOut:
    # Покупателю статус отправки в Odoo не показываем: для него заявка просто принята
    return WholesaleOut(id=req.id, number=req.number, status="accepted", duplicate=duplicate)


@router.get("/api/wholesale/config", response_model=WholesaleConfigOut)
def wholesale_config():
    return WholesaleConfigOut(
        min_total_quantity=settings.wholesale_min_total_quantity,
        max_line_quantity=settings.wholesale_max_line_quantity,
        max_lines=settings.wholesale_max_lines,
    )


@router.post("/api/wholesale", response_model=WholesaleOut)
def create_request(
    data: WholesaleCreate,
    request: Request,
    background: BackgroundTasks,
    user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    # 1. Повтор той же отправки (двойной клик, обрыв связи): отдаём уже принятую заявку
    existing = db.scalar(select(WholesaleRequest).where(WholesaleRequest.idempotency_key == data.idempotency_key))
    if existing:
        return _out(existing, duplicate=True)

    # 2. Бот заполнил скрытое поле: делаем вид, что приняли, ничего не сохраняя
    if data.website:
        log.info("Оптовая заявка: сработала ловушка для ботов")
        return WholesaleOut(id=0, number="WS-00000", status="accepted")

    ip = request.client.host if request.client else "unknown"
    # Блокируем уже исчерпавших лимит, но в счёт идут только ПРИНЯТЫЕ заявки (hit ниже, после коммита):
    # отклонённые валидацией попытки (мало штук, опечатка в email) лимит не расходуют
    if by_ip.is_blocked(ip):
        raise HTTPException(429, "Слишком много заявок с вашего адреса. Попробуйте через час.",
                            headers={"Retry-After": str(by_ip.retry_after(ip) or 3600)})

    # 3. Товары и цены только из нашей базы. Одинаковые товары в разных строках складываем
    lines: dict[int, int] = {}
    for item in data.items:
        lines[item.product_id] = lines.get(item.product_id, 0) + item.quantity
    if any(q > settings.wholesale_max_line_quantity for q in lines.values()):
        raise HTTPException(422, f"Не больше {settings.wholesale_max_line_quantity} шт. одного товара")
    products = {p.id: p for p in db.scalars(select(Product).where(Product.id.in_(lines), Product.is_active))}
    missing = sorted(set(lines) - set(products))
    if missing:
        raise HTTPException(422, "Некоторых товаров больше нет в каталоге. Уберите их из заявки и отправьте снова.")
    total_qty = sum(lines.values())
    if total_qty < settings.wholesale_min_total_quantity:
        raise HTTPException(422, f"Минимальный объём оптовой заявки: {settings.wholesale_min_total_quantity} шт. Сейчас: {total_qty}.")

    # 4. Та же заявка, отправленная заново с другим ключом (например, после перезагрузки страницы)
    fingerprint = _fingerprint(data.email, lines)
    since = datetime.now(timezone.utc) - timedelta(minutes=settings.wholesale_dedupe_minutes)
    same = db.scalar(select(WholesaleRequest).where(WholesaleRequest.fingerprint == fingerprint, WholesaleRequest.created_at > since)
                     .order_by(WholesaleRequest.id.desc()))
    if same:
        return _out(same, duplicate=True)

    for p in products.values():
        if not p.sku:  # товар добавлен вручную после миграции: артикул нужен для сопоставления с Odoo
            p.sku = f"SHOP-{p.id:04d}"

    req = WholesaleRequest(
        idempotency_key=data.idempotency_key, fingerprint=fingerprint, user_id=user.id if user else None,
        name=data.name, company=data.company, email=data.email, phone=data.phone, comment=data.comment,
        consent_at=datetime.now(timezone.utc), total_quantity=total_qty,
        total_cents=sum(products[pid].price_cents * q for pid, q in lines.items()), currency=settings.currency,
        items=[
            WholesaleRequestItem(product_id=pid, sku=products[pid].sku, name=products[pid].name, quantity=q,
                                 unit_price_cents=products[pid].price_cents)
            for pid, q in lines.items()
        ],
    )
    db.add(req)
    try:
        db.commit()  # заявка сохранена: что бы ни случилось дальше, она не потеряна
    except IntegrityError:
        # Две одинаковые отправки одновременно: вторая упёрлась в UNIQUE(idempotency_key)
        db.rollback()
        existing = db.scalar(select(WholesaleRequest).where(WholesaleRequest.idempotency_key == data.idempotency_key))
        if existing:
            return _out(existing, duplicate=True)
        raise

    by_ip.hit(ip)

    # Только после коммита, и уже после ответа покупателю: Celery увидит заявку в БД, а медленный брокер не задержит ответ
    background.add_task(enqueue, req.id)
    return _out(req)


# --- Для администратора: посмотреть и повторить вручную ------------------------------------------------

@router.get("/api/admin/wholesale", response_model=list[WholesaleAdminOut])
def admin_list(status: str | None = None, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    query = select(WholesaleRequest).order_by(WholesaleRequest.id.desc()).limit(100)
    if status:
        query = query.where(WholesaleRequest.status == status)
    return [WholesaleAdminOut(number=r.number, **{k: getattr(r, k) for k in WholesaleAdminOut.model_fields if k != "number"})
            for r in db.scalars(query)]


@router.post("/api/admin/wholesale/{request_id}/retry", response_model=WholesaleAdminOut)
def admin_retry(request_id: int, background: BackgroundTasks, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Повторить отправку failed-заявки. Уже созданные в Odoo записи не дублируются: шаги продолжаются с места сбоя."""
    req = db.get(WholesaleRequest, request_id)
    if not req:
        raise HTTPException(404, "Заявка не найдена")
    if req.status != FAILED:
        raise HTTPException(409, f"Повторить можно только заявку со статусом failed (сейчас: {req.status})")
    reset_for_retry(db, req)
    background.add_task(enqueue, req.id)
    return WholesaleAdminOut(number=req.number, **{k: getattr(req, k) for k in WholesaleAdminOut.model_fields if k != "number"})
