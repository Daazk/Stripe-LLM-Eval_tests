"""Индексы под реальные запросы приложения

  ix_product_name_trgm, ix_product_description_trgm   GIN pg_trgm: поиск ILIKE '%слово%' (каталог и инструмент search_products).
      Обычный индекс такой запрос не ускоряет вообще; на 500 000 строк поиск редкого слова 598 мс -> 1 мс.
  ix_product_price (price_cents, id)                  «самое дешёвое / дорогое» без категории: ORDER BY price_cents, id LIMIT n
  ix_product_category_price (category, price_cents, id)  то же внутри категории; заменяет ix_product_category
  ix_orders_user_id_id (user_id, id)                  «мои заказы»: WHERE user_id = ? ORDER BY id DESC LIMIT n; заменяет ix_orders_user_id
  ix_sessions_expires_at                              фоновая очистка: DELETE ... WHERE expires_at < now()

CREATE INDEX без CONCURRENTLY: на таблице с большой нагрузкой записи это блокирует вставки на время построения;
для магазина с тысячами строк это доли секунды. Для боевой базы индексы создают CONCURRENTLY вне транзакции.

Revision ID: 0002
Revises: 0001
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute("CREATE INDEX IF NOT EXISTS ix_product_name_trgm ON product USING gin (name gin_trgm_ops)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_product_description_trgm ON product USING gin (description gin_trgm_ops)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_product_price ON product (price_cents, id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_product_category_price ON product (category, price_cents, id)")
    op.execute("DROP INDEX IF EXISTS ix_product_category")
    op.execute("CREATE INDEX IF NOT EXISTS ix_orders_user_id_id ON orders (user_id, id)")
    op.execute("DROP INDEX IF EXISTS ix_orders_user_id")
    op.execute("CREATE INDEX IF NOT EXISTS ix_sessions_expires_at ON sessions (expires_at)")


def downgrade() -> None:
    op.execute("CREATE INDEX IF NOT EXISTS ix_product_category ON product (category)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_orders_user_id ON orders (user_id)")
    for name in ("ix_sessions_expires_at", "ix_orders_user_id_id", "ix_product_category_price", "ix_product_price",
                 "ix_product_description_trgm", "ix_product_name_trgm"):
        op.execute(f"DROP INDEX IF EXISTS {name}")
    # Расширение pg_trgm оставляем: им могут пользоваться другие объекты
