"""Задачи Celery: тонкие обёртки над сервисом и настройки надёжности."""

import pytest
from sqlalchemy import text

from app.core.database import SessionLocal
from app.services import wholesale as svc
from tests.services.test_wholesale_processing import make_request


def test_requeue_task_enqueues_due_requests(monkeypatch):
    from unittest.mock import MagicMock

    from app.tasks import wholesale as tasks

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

    from app.tasks import wholesale as tasks

    rid = make_request()
    monkeypatch.setattr(svc, "process", lambda _id: svc.Outcome("retry", 42.0))
    apply = MagicMock()
    monkeypatch.setattr(tasks.send_to_odoo, "apply_async", apply)
    assert tasks.send_to_odoo.run(rid) == "retry"
    apply.assert_called_once_with(args=[rid], countdown=42.0)


def test_celery_is_configured_for_reliability():
    from app.tasks.celery_app import celery_app

    assert celery_app.conf.task_acks_late is True and celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.tasks["wholesale.send_to_odoo"].acks_late is True
    assert "wholesale.requeue_stuck" in {e["task"] for e in celery_app.conf.beat_schedule.values()}




@pytest.mark.parametrize("status", ["done", "failed", "skipped"])
def test_terminal_outcomes_are_not_requeued(monkeypatch, status):
    from unittest.mock import MagicMock

    from app.tasks import wholesale as tasks

    monkeypatch.setattr(svc, "process", lambda _id: svc.Outcome(status))
    apply = MagicMock()
    monkeypatch.setattr(tasks.send_to_odoo, "apply_async", apply)
    assert tasks.send_to_odoo.run(1) == status
    assert not apply.called


def test_disabled_integration_is_rescheduled(monkeypatch):
    from unittest.mock import MagicMock

    from app.tasks import wholesale as tasks

    monkeypatch.setattr(svc, "process", lambda _id: svc.Outcome("disabled", 300.0))
    apply = MagicMock()
    monkeypatch.setattr(tasks.send_to_odoo, "apply_async", apply)
    tasks.send_to_odoo.run(5)
    apply.assert_called_once_with(args=[5], countdown=300.0)


def test_requeue_with_nothing_due_returns_zero(monkeypatch):
    from unittest.mock import MagicMock

    from app.tasks import wholesale as tasks

    delay = MagicMock()
    monkeypatch.setattr(tasks.send_to_odoo, "delay", delay)
    assert tasks.requeue_stuck() == 0 and not delay.called


def test_task_names_are_explicit_and_stable():
    """Имена задач лежат в сообщениях брокера и в расписании beat: их нельзя менять при переносе модулей."""
    from app.tasks.celery_app import celery_app

    celery_app.loader.import_default_modules()
    assert {"wholesale.send_to_odoo", "wholesale.requeue_stuck"} <= set(celery_app.tasks)
    entry = celery_app.conf.beat_schedule["requeue-wholesale"]
    assert entry["task"] == "wholesale.requeue_stuck" and entry["schedule"] == 30.0


def test_broker_publish_fails_fast():
    """Недоступный брокер не должен подвешивать ответ покупателю."""
    from app.tasks.celery_app import celery_app

    opts = celery_app.conf.broker_transport_options
    assert opts["socket_connect_timeout"] <= 2 and celery_app.conf.task_publish_retry_policy["max_retries"] <= 1
