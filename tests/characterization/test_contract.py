"""Контракт приложения: то, что НЕ должно меняться при перестановке модулей.

HTTP API (OpenAPI целиком), имена задач Celery и расписание beat, переменные окружения (поля Settings),
таблицы и колонки БД. Эталон лежит в contract.json и снят с кода ДО рефакторинга структуры.
Намеренно меняете API или схему: `UPDATE_CONTRACT=1 pytest tests/characterization` и закоммитьте новый эталон.
"""

import json
import os
from pathlib import Path

from sqlalchemy import text

from app.core.config import Settings
from app.core.database import engine

FILE = Path(__file__).with_name("contract.json")


def current() -> dict:
    from app.main import app
    from app.worker.celery_app import celery_app

    celery_app.loader.import_default_modules()
    tasks = sorted(n for n in celery_app.tasks if not n.startswith("celery."))
    beat = {k: {"task": v["task"], "schedule": v["schedule"]} for k, v in celery_app.conf.beat_schedule.items()}
    with engine.connect() as c:
        rows = c.execute(text(
            "SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name <> 'alembic_version' ORDER BY 1, ordinal_position"
        )).all()
    tables: dict[str, list[str]] = {}
    for table, column, dtype, nullable in rows:
        tables.setdefault(table, []).append(f"{column}:{dtype}:{nullable}")
    return {
        "openapi": json.loads(json.dumps(app.openapi(), sort_keys=True)),
        "celery_tasks": tasks,
        "celery_beat": beat,
        "celery_acks_late": celery_app.conf.task_acks_late,
        "env_settings": sorted(Settings.model_fields),
        "tables": tables,
    }


def test_contract_unchanged():
    now = current()
    if os.environ.get("UPDATE_CONTRACT"):
        FILE.write_text(json.dumps(now, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    expected = json.loads(FILE.read_text())
    for key in expected:
        assert now[key] == expected[key], f"Изменился контракт: {key}"
    assert set(now) == set(expected)
