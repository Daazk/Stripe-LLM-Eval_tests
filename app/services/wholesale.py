"""Обработка оптовой заявки: захват, шаги отправки в Odoo, повторы, финальные статусы.

Здесь вся логика без Celery (задача в app/tasks/wholesale.py только вызывает process): так её проще проверять тестами.

Надёжность:
  * заявка сначала сохранена в нашей БД (pending), Celery получает только её id;
  * захват заявки одним UPDATE ... RETURNING: два воркера не возьмут одну заявку, а умерший воркер теряет её
    через wholesale_lease_seconds (тогда захватит другой);
  * после каждого шага ID записи Odoo сохраняется и коммитится: повтор продолжает с места сбоя;
  * каждый захват тратит попытку, поэтому «ядовитая» заявка не крутится вечно (даже если воркер каждый раз падает);
  * временные ошибки: пауза растёт по степеням двойки с jitter; ошибки данных: сразу failed.
"""

import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.wholesale import DONE, FAILED, PENDING, PROCESSING, WholesaleRequest
from app.integrations.odoo import client as odoo_client
from app.integrations.odoo import wholesale as odoo_steps

log = logging.getLogger("uvicorn.error")

PRODUCT_SYNC_LOCK = 7_301_001  # ключ advisory-блокировки: два воркера не создают один товар в Odoo одновременно


@dataclass
class Outcome:
    status: str  # done | retry | failed | skipped | disabled
    delay: float = 0.0  # для retry/disabled: через сколько секунд повторить


def backoff_delay(attempts: int) -> float:
    """Пауза перед следующей попыткой: base * 2^(n-1) с разбросом ±50% (jitter), не больше потолка."""
    raw = settings.wholesale_backoff_base_seconds * 2 ** max(0, attempts - 1)
    return min(settings.wholesale_backoff_cap_seconds, raw * random.uniform(0.5, 1.5))


def claim(db: Session, request_id: int) -> WholesaleRequest | None:
    """Атомарно берёт заявку в работу. None: уже обработана, ещё рано повторять или её держит другой воркер."""
    lease = timedelta(seconds=settings.wholesale_lease_seconds)
    stmt = (
        update(WholesaleRequest)
        .where(
            WholesaleRequest.id == request_id,
            WholesaleRequest.attempts < settings.wholesale_max_attempts,
            (
                ((WholesaleRequest.status == PENDING) & (WholesaleRequest.next_attempt_at <= func.now()))
                | ((WholesaleRequest.status == PROCESSING) & (WholesaleRequest.claimed_at < func.now() - lease))
            ),
        )
        .values(status=PROCESSING, claimed_at=func.now(), attempts=WholesaleRequest.attempts + 1)
        .returning(WholesaleRequest.id)
    )
    got = db.execute(stmt).scalar()
    db.commit()
    if got is None:
        return None
    db.expire_all()
    return db.get(WholesaleRequest, request_id)


def _finish(db: Session, req: WholesaleRequest, **values) -> None:
    for k, v in values.items():
        setattr(req, k, v)
    req.claimed_at = None
    db.commit()


def _run_steps(db: Session, o: odoo_client.OdooClient, req: WholesaleRequest) -> None:
    """Шаги по порядку; ID сохраняется и коммитится после каждого, поэтому повтор пропускает сделанное."""
    if not req.odoo_partner_id:
        req.odoo_partner_id = odoo_steps.ensure_partner(o, req)
        db.commit()
    if not req.odoo_lead_id:
        req.odoo_lead_id = odoo_steps.ensure_lead(o, req)
        db.commit()
    if any(not i.odoo_product_id for i in req.items):
        # Транзакционная блокировка: снимается коммитом ниже. Нужна, чтобы параллельные заявки не создали товар дважды
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": PRODUCT_SYNC_LOCK})
        for item in req.items:
            if not item.odoo_product_id:
                item.odoo_product_id = odoo_steps.resolve_product(o, item.sku, item.name, item.unit_price_cents)
        db.commit()
    if not req.odoo_order_id:
        req.odoo_order_id = odoo_steps.ensure_quotation(o, req)
        db.commit()
    if not req.odoo_activity_id:
        req.odoo_activity_id = odoo_steps.ensure_activity(o, req)
        db.commit()


def process(request_id: int, client_factory: Callable[[], odoo_client.OdooClient] = odoo_client.OdooClient, session_factory=SessionLocal) -> Outcome:
    with session_factory() as db:
        req = claim(db, request_id)
        if req is None:
            return Outcome("skipped")
        try:
            _run_steps_with_client(db, client_factory, req)
        except odoo_client.OdooDisabled:
            # Интеграция выключена: не тратим попытку, ждём включения
            db.rollback()
            delay = 300.0
            _finish(db, req, status=PENDING, attempts=max(0, req.attempts - 1),
                    next_attempt_at=func.now() + timedelta(seconds=delay), last_error="Odoo выключена (ODOO_URL пуст)")
            return Outcome("disabled", delay)
        except odoo_client.TransientError as e:
            db.rollback()
            db.refresh(req)
            if req.attempts >= settings.wholesale_max_attempts:
                log.error("Оптовая заявка %s: попытки исчерпаны (%s), статус failed: %s", req.number, req.attempts, e)
                _finish(db, req, status=FAILED, last_error=f"Попытки исчерпаны: {e}")
                return Outcome("failed")
            delay = backoff_delay(req.attempts)
            log.warning("Оптовая заявка %s: попытка %s не удалась (%s), повтор через %.0f с", req.number, req.attempts, e, delay)
            _finish(db, req, status=PENDING, last_error=str(e), next_attempt_at=func.now() + timedelta(seconds=delay))
            return Outcome("retry", delay)
        except odoo_client.PermanentError as e:
            db.rollback()
            db.refresh(req)
            log.error("Оптовая заявка %s: ошибка данных, повтор не поможет: %s", req.number, e)
            _finish(db, req, status=FAILED, last_error=str(e))
            return Outcome("failed")
        except Exception as e:  # непредвиденное: не повторяем вслепую, оператор разберётся и нажмёт «повторить»
            db.rollback()
            db.refresh(req)
            log.exception("Оптовая заявка %s: непредвиденная ошибка", req.number)
            _finish(db, req, status=FAILED, last_error=f"Непредвиденная ошибка: {type(e).__name__}: {e}")
            return Outcome("failed")
        _finish(db, req, status=DONE, last_error=None, done_at=func.now())
        log.info("Оптовая заявка %s отправлена в Odoo: lead=%s order=%s", req.number, req.odoo_lead_id, req.odoo_order_id)
        return Outcome("done")


def _run_steps_with_client(db: Session, client_factory, req: WholesaleRequest) -> None:
    _run_steps(db, client_factory(), req)


def reset_for_retry(db: Session, req: WholesaleRequest) -> None:
    """Ручной повтор из админки: заявка снова pending, счётчик попыток с нуля, созданные в Odoo записи сохраняются."""
    req.status = PENDING
    req.attempts = 0
    req.claimed_at = None
    req.next_attempt_at = func.now()
    db.commit()


def due_request_ids(db: Session, limit: int = 200) -> list[int]:
    """Что пора (пере)поставить в очередь: pending, у которых наступило время (с запасом: сообщение в брокере
    могло потеряться), и processing с истёкшей арендой (воркер умер). Исчерпавшие попытки помечаются failed."""
    grace = timedelta(seconds=settings.wholesale_sweep_seconds)
    lease = timedelta(seconds=settings.wholesale_lease_seconds)
    # Воркер каждый раз умирал на этой заявке: попытки кончились, а она всё ещё processing
    stuck = db.scalars(select(WholesaleRequest).where(
        WholesaleRequest.status == PROCESSING, WholesaleRequest.claimed_at < func.now() - lease,
        WholesaleRequest.attempts >= settings.wholesale_max_attempts))
    for r in stuck:
        log.error("Оптовая заявка %s: воркер не завершил её за %s попыток, статус failed", r.number, r.attempts)
        r.status, r.claimed_at, r.last_error = FAILED, None, "Воркер не завершил обработку (аварийное завершение)"
    db.commit()
    rows = db.scalars(
        select(WholesaleRequest.id)
        .where(
            WholesaleRequest.attempts < settings.wholesale_max_attempts,
            ((WholesaleRequest.status == PENDING) & (WholesaleRequest.next_attempt_at < func.now() - grace))
            | ((WholesaleRequest.status == PROCESSING) & (WholesaleRequest.claimed_at < func.now() - lease)),
        )
        .order_by(WholesaleRequest.id)
        .limit(limit)
    )
    return list(rows)
