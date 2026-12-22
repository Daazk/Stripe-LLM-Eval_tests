"""Каталог MVP: таблица категорий, витринные поля товара, живой набор товаров

  category                         название, slug, слоган и описание раздела (для страниц каталога)
  product.is_active                скрытые товары не видны в каталоге, поиске и ассистенту, но остаются в заказах
  product.featured                 «Выбор магазина» на главной
  product.icon, product.hue        иллюстрация товара рисуется на фронтенде (тип значка и оттенок)
  product.specs                    характеристики [[название, значение], ...]

Синтетические товары нагрузочного набора (название вида «Кружка Git Eco · S02960») скрываются:
они нужны для проверки производительности, а не для витрины. Данные каталога берутся из alembic/catalog.json.
Миграция повторяема: товары обновляются по названию.

Revision ID: 0003
Revises: 0002
"""
import json
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

CATALOG = Path(__file__).resolve().parents[1] / "catalog.json"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS category (
            id           SERIAL PRIMARY KEY,
            name         VARCHAR(50)  NOT NULL UNIQUE,
            slug         VARCHAR(60)  NOT NULL UNIQUE,
            tagline      VARCHAR(200) NOT NULL DEFAULT '',
            description  TEXT         NOT NULL DEFAULT '',
            icon         VARCHAR(30)  NOT NULL DEFAULT 'gift',
            sort_order   INTEGER      NOT NULL DEFAULT 100
        )
    """)
    op.execute("ALTER TABLE product ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE")
    op.execute("ALTER TABLE product ADD COLUMN IF NOT EXISTS featured BOOLEAN NOT NULL DEFAULT FALSE")
    op.execute("ALTER TABLE product ADD COLUMN IF NOT EXISTS icon VARCHAR(30) NOT NULL DEFAULT 'gift'")
    op.execute("ALTER TABLE product ADD COLUMN IF NOT EXISTS hue INTEGER NOT NULL DEFAULT 160")
    op.execute("ALTER TABLE product ADD COLUMN IF NOT EXISTS specs JSONB NOT NULL DEFAULT '[]'::jsonb")

    conn = op.get_bind()
    data = json.loads(CATALOG.read_text(encoding="utf-8"))

    for c in data["categories"]:
        conn.execute(sa.text("""
            INSERT INTO category (name, slug, tagline, description, icon, sort_order)
            VALUES (:name, :slug, :tagline, :description, :icon, :sort)
            ON CONFLICT (name) DO UPDATE SET slug = EXCLUDED.slug, tagline = EXCLUDED.tagline,
                description = EXCLUDED.description, icon = EXCLUDED.icon, sort_order = EXCLUDED.sort_order
        """), c)

    # Сначала скрываем нагрузочный набор, потом (ниже) обновляем живой каталог
    op.execute(r"UPDATE product SET is_active = FALSE WHERE name ~ ' · S[0-9]+$'")

    for p in data["products"]:
        conn.execute(sa.text("""
            INSERT INTO product (name, description, price_cents, category, is_active, featured, icon, hue, specs)
            VALUES (:name, :description, :price_cents, :category, TRUE, :featured, :icon, :hue, CAST(:specs AS jsonb))
            ON CONFLICT (name) DO UPDATE SET description = EXCLUDED.description, price_cents = EXCLUDED.price_cents,
                category = EXCLUDED.category, is_active = TRUE, featured = EXCLUDED.featured,
                icon = EXCLUDED.icon, hue = EXCLUDED.hue, specs = EXCLUDED.specs
        """), {**p, "featured": p.get("featured", False), "specs": json.dumps(p["specs"], ensure_ascii=False)})

    op.execute("CREATE INDEX IF NOT EXISTS ix_product_active_category ON product (category, id) WHERE is_active")
    op.execute("CREATE INDEX IF NOT EXISTS ix_product_featured ON product (id) WHERE is_active AND featured")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_product_featured")
    op.execute("DROP INDEX IF EXISTS ix_product_active_category")
    for col in ("specs", "hue", "icon", "featured", "is_active"):
        op.execute(f"ALTER TABLE product DROP COLUMN IF EXISTS {col}")
    op.execute("DROP TABLE IF EXISTS category")
