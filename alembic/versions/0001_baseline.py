"""Исходная схема: всё, что раньше применялось вручную из db/schema.sql

Файл db/schema.sql идемпотентен (CREATE ... IF NOT EXISTS, INSERT ... ON CONFLICT), поэтому эта миграция
одинаково работает на пустой базе и на базе, где схему уже применяли вручную: ничего не ломает и не дублирует.
Дальше схема меняется ТОЛЬКО новыми миграциями; db/schema.sql больше не правится (это снимок на момент перехода).

Revision ID: 0001
Revises:
"""
from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

SCHEMA = Path(__file__).resolve().parents[2] / "db" / "schema.sql"


def upgrade() -> None:
    # exec_driver_sql, а не op.execute: в схеме есть двоеточия и проценты, которые text() принял бы за параметры
    op.get_bind().exec_driver_sql(SCHEMA.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise RuntimeError("Исходную схему откатывать нельзя: это удалило бы все данные магазина")
