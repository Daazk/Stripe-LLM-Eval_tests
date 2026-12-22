import logging

from app.core.database import SessionLocal
from app.services import wholesale as svc
from app.worker.celery_app import celery_app

log = logging.getLogger("uvicorn.error")


@celery_app.task(name="wholesale.send_to_odoo", acks_late=True, reject_on_worker_lost=True)
def send_to_odoo(request_id: int) -> str:
    """Отправка одной заявки в Odoo. В задачу передаётся только id: все данные берутся из БД."""
    outcome = svc.process(request_id)
    if outcome.status in ("retry", "disabled"):
        # Повтор с паузой. Если это сообщение потеряется, заявку всё равно подберёт requeue_stuck
        send_to_odoo.apply_async(args=[request_id], countdown=outcome.delay)
    return outcome.status


@celery_app.task(name="wholesale.requeue_stuck")
def requeue_stuck() -> int:
    """Beat: ставит в очередь заявки, которые не ушли (брокер был недоступен, сообщение потерялось, воркер умер)."""
    with SessionLocal() as db:
        ids = svc.due_request_ids(db)
    for request_id in ids:
        send_to_odoo.delay(request_id)
    if ids:
        log.info("Оптовые заявки: переставлено в очередь %s", ids)
    return len(ids)
