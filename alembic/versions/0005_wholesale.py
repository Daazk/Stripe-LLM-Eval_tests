"""Оптовые заявки и артикулы товаров

  product.sku               артикул (SHOP-0001...), совпадает с default_code в Odoo; существующим товарам присваивается по id
  wholesale_request         заявка: контакты, согласие, статус отправки в Odoo, ID созданных там записей
  wholesale_request_item    строки заявки со снимком названия, артикула и цены

Revision ID: 0005
Revises: 0004
"""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE product ADD COLUMN sku VARCHAR(40)")
    op.execute("UPDATE product SET sku = 'SHOP-' || lpad(id::text, 4, '0')")
    op.execute("ALTER TABLE product ADD CONSTRAINT uq_product_sku UNIQUE (sku)")
    op.execute("""
        CREATE TABLE wholesale_request (
            id               SERIAL PRIMARY KEY,
            idempotency_key  VARCHAR(64)  NOT NULL UNIQUE,
            fingerprint      VARCHAR(64)  NOT NULL,
            user_id          INTEGER REFERENCES users (id) ON DELETE SET NULL,
            name             VARCHAR(100) NOT NULL,
            company          VARCHAR(150) NOT NULL DEFAULT '',
            email            VARCHAR(254) NOT NULL,
            phone            VARCHAR(30)  NOT NULL,
            comment          TEXT         NOT NULL DEFAULT '',
            consent_at       TIMESTAMPTZ  NOT NULL,
            total_quantity   INTEGER      NOT NULL CHECK (total_quantity > 0),
            total_cents      BIGINT       NOT NULL CHECK (total_cents >= 0),
            currency         VARCHAR(3)   NOT NULL,
            status           VARCHAR(12)  NOT NULL DEFAULT 'pending'
                             CHECK (status IN ('pending', 'processing', 'done', 'failed')),
            attempts         INTEGER      NOT NULL DEFAULT 0,
            next_attempt_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
            claimed_at       TIMESTAMPTZ,
            last_error       TEXT,
            odoo_partner_id  INTEGER,
            odoo_lead_id     INTEGER,
            odoo_order_id    INTEGER,
            odoo_activity_id INTEGER,
            created_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
            updated_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
            done_at          TIMESTAMPTZ
        )
    """)
    op.execute("CREATE INDEX ix_wholesale_request_status ON wholesale_request (status, next_attempt_at)")
    op.execute("CREATE INDEX ix_wholesale_request_dedupe ON wholesale_request (fingerprint, created_at)")
    op.execute("""
        CREATE TABLE wholesale_request_item (
            id               SERIAL PRIMARY KEY,
            request_id       INTEGER      NOT NULL REFERENCES wholesale_request (id) ON DELETE CASCADE,
            product_id       INTEGER      NOT NULL REFERENCES product (id),
            sku              VARCHAR(40),
            name             VARCHAR(200) NOT NULL,
            quantity         INTEGER      NOT NULL CHECK (quantity > 0),
            unit_price_cents INTEGER      NOT NULL CHECK (unit_price_cents >= 0),
            odoo_product_id  INTEGER
        )
    """)
    op.execute("CREATE INDEX ix_wholesale_request_item_request_id ON wholesale_request_item (request_id)")


def downgrade() -> None:
    op.execute("DROP TABLE wholesale_request_item")
    op.execute("DROP TABLE wholesale_request")
    op.execute("ALTER TABLE product DROP CONSTRAINT uq_product_sku")
    op.execute("ALTER TABLE product DROP COLUMN sku")
