"""Настройка Celery. Запуск (в docker compose это сервисы worker и beat):

    celery -A app.tasks.celery_app worker -l info
    celery -A app.tasks.celery_app beat -l info
"""

from celery import Celery

from app.core.config import settings

# Адрес-заглушка, если брокер не настроен: приложение и тесты импортируются, а отправка ловит ошибку подключения
celery_app = Celery("shop", broker=settings.celery_broker_url or "memory://", include=["app.tasks.wholesale"])

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    # Задача подтверждается брокеру только после выполнения: если воркер упадёт посреди работы, сообщение вернётся
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,  # воркер не набирает про запас задач, которые может потерять
    # Публикация из API не должна подвешивать ответ покупателю, если брокер лежит: быстро сдаёмся,
    # заявка остаётся pending в БД, и её подберёт beat
    broker_connection_timeout=2,
    broker_transport_options={"socket_timeout": 2, "socket_connect_timeout": 2, "visibility_timeout": 3600},
    task_publish_retry=True,
    task_publish_retry_policy={"max_retries": 1, "interval_start": 0, "interval_step": 0.2, "interval_max": 0.5},
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "requeue-wholesale": {
            "task": "wholesale.requeue_stuck",
            "schedule": float(settings.wholesale_sweep_seconds),
        },
    },
)
