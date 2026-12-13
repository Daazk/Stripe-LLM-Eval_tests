"""Окружение Alembic.

Миграции выполняет ВЛАДЕЛЕЦ базы (в Docker это stripe_app), а приложение работает под ролью stripe_runtime,
у которой нет прав менять схему (см. db/roles.sql). Поэтому URL для миграций отдельный: MIGRATION_DATABASE_URL.
Если он не задан (локальный запуск без Docker), берётся DATABASE_URL.

Модели SQLAlchemy тут не используются: миграции написаны вручную, автогенерация (--autogenerate) не подключена.
Часть объектов (индексы, триграммы, CHECK) в моделях не описана, и автогенерация предложила бы их удалить.
"""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def _url() -> str:
    url = os.getenv("MIGRATION_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not url:
        raise SystemExit("Задайте MIGRATION_DATABASE_URL (или DATABASE_URL): адрес базы от имени владельца")
    return url


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()
            # Служебная таблица Alembic создаётся владельцем, и права по умолчанию (db/roles.sql) выдали бы на неё
            # DML роли приложения. Номер версии миграций приложение менять не должно.
            connection.exec_driver_sql(
                "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'stripe_runtime') THEN "
                "REVOKE ALL ON alembic_version FROM stripe_runtime; END IF; END $$"
            )


if context.is_offline_mode():
    raise SystemExit("Офлайн-режим (генерация SQL) не поддерживается: используйте alembic upgrade head")
run_migrations_online()
