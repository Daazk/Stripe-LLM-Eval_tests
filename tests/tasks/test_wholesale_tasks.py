"""Задачи Celery: тонкие обёртки над сервисом и настройки надёжности."""

import pytest
from sqlalchemy import text

from app.core.database import SessionLocal
from app.services import wholesale as svc
from tests.services.test_wholesale_processing import make_request


def test_requeue_task_enqueues_due_requests(monkeypatch):
    from unittest.mock import MagicMock

    from app.worker import tasks

    rid = make_request()
    with SessionLocal() as db:
        db.execute(text("UPDATE wholesale_request SET next_attempt_at = now() - interval '5 minutes'"))
        db.commit()
    delay = MagicMock()
    monkeypatch.setattr(tasks.send_to_odoo, "delay", delay)
    assert tasks.requeue_stuck() == 1
    delay.assert_called_once_with(rid)


def test_task_schedules_retry_with_countdown(monkeypatch):
    from unittest.mock import MagicMock

    from app.worker import tasks

    rid = make_request()
    monkeypatch.setattr(svc, "process", lambda _id: svc.Outcome("retry", 42.0))
    apply = MagicMock()
    monkeypatch.setattr(tasks.send_to_odoo, "apply_async", apply)
    assert tasks.send_to_odoo.run(rid) == "retry"
    apply.assert_called_once_with(args=[rid], countdown=42.0)


def test_celery_is_configured_for_reliability():
    from app.worker.celery_app import celery_app

    assert celery_app.conf.task_acks_late is True and celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.tasks["wholesale.send_to_odoo"].acks_late is True
    assert "wholesale.requeue_stuck" in {e["task"] for e in celery_app.conf.beat_schedule.values()}


