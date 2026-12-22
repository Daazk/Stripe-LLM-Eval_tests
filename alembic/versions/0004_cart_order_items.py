"""Корзина и заказы из нескольких позиций

  order_item   позиции заказа: товар, количество и цена за единицу на момент заказа (цена товара потом может измениться)
  cart_item    корзина пользователя на сервере: одна строка на товар, количество 1-10
  orders       колонки product_id и quantity переезжают в order_item и удаляются

Существующие заказы переносятся: каждый становится заказом с одной позицией.

Revision ID: 0004
Revises: 0003
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE order_item (
            id               SERIAL PRIMARY KEY,
            order_id         INTEGER NOT NULL REFERENCES orders (id) ON DELETE CASCADE,
            product_id       INTEGER NOT NULL REFERENCES product (id),
            quantity         INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 10),
            unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0)
        )
    """)
    op.execute("CREATE INDEX ix_order_item_order_id ON order_item (order_id)")
    op.execute("""
        INSERT INTO order_item (order_id, product_id, quantity, unit_price_cents)
        SELECT id, product_id, quantity, amount_cents / quantity FROM orders
    """)
    op.execute("ALTER TABLE orders DROP COLUMN product_id, DROP COLUMN quantity")
    op.execute("""
        CREATE TABLE cart_item (
            user_id    INTEGER     NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            product_id INTEGER     NOT NULL REFERENCES product (id) ON DELETE CASCADE,
            quantity   INTEGER     NOT NULL CHECK (quantity BETWEEN 1 AND 10),
            added_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, product_id)
        )
    """)


def downgrade() -> None:
    # Обратный переход оставляет у заказа только первую позицию: остальные при этом теряются
    op.execute("ALTER TABLE orders ADD COLUMN product_id INTEGER REFERENCES product (id), ADD COLUMN quantity INTEGER")
    op.execute("""
        UPDATE orders o SET product_id = i.product_id, quantity = i.quantity
        FROM (SELECT DISTINCT ON (order_id) order_id, product_id, quantity FROM order_item ORDER BY order_id, id) i
        WHERE i.order_id = o.id
    """)
    op.execute("ALTER TABLE orders ALTER COLUMN product_id SET NOT NULL, ALTER COLUMN quantity SET NOT NULL")
    op.execute("DROP TABLE cart_item")
    op.execute("DROP TABLE order_item")
