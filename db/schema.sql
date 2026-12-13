-- Таблицы и тестовые товары. Скрипт можно запускать повторно.
--   psql postgresql://stripe_app:stripe_pass@localhost:5432/stripe_shop -f db/schema.sql

CREATE TABLE IF NOT EXISTS users (
    id          SERIAL PRIMARY KEY,
    email       VARCHAR(255) NOT NULL UNIQUE,
    name        VARCHAR(100) NOT NULL,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS product (
    id           SERIAL PRIMARY KEY,
    name         VARCHAR(200) NOT NULL UNIQUE,
    description  TEXT         NOT NULL DEFAULT '',
    -- Деньги храним целым числом в минимальных единицах (центах): так же их принимает Stripe
    price_cents  INTEGER      NOT NULL CHECK (price_cents >= 50),
    category     VARCHAR(50)  NOT NULL DEFAULT 'Прочее'
);

CREATE TABLE IF NOT EXISTS orders (
    id                        SERIAL PRIMARY KEY,
    user_id                   INTEGER     NOT NULL REFERENCES users (id),
    product_id                INTEGER     NOT NULL REFERENCES product (id),
    quantity                  INTEGER     NOT NULL CHECK (quantity BETWEEN 1 AND 10),
    -- Сумма фиксируется в момент заказа: цена товара потом может измениться
    amount_cents              INTEGER     NOT NULL,
    currency                  VARCHAR(3)  NOT NULL,
    -- Меняется только по событиям от Stripe (webhook)
    status                    VARCHAR(20) NOT NULL DEFAULT 'pending'
                              CHECK (status IN ('pending', 'paid', 'failed', 'expired')),
    stripe_session_id         VARCHAR(255) UNIQUE,
    stripe_payment_intent_id  VARCHAR(255),
    created_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    paid_at                   TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_orders_user_id ON orders (user_id);

-- ---------------------------------------------------------------------------
-- Авторизация. Блок идемпотентен: его можно выполнять на уже существующей базе.
-- ---------------------------------------------------------------------------
-- Хэш пароля (argon2id). NULL у старых учебных пользователей, созданных до авторизации:
-- войти ими нельзя, удалите их (см. README) и зарегистрируйтесь заново.
ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS is_admin BOOLEAN NOT NULL DEFAULT FALSE;

-- Серверные сессии. В cookie лежит случайный токен, а здесь только его SHA-256:
-- утечка таблицы не даёт украсть чужую сессию.
CREATE TABLE IF NOT EXISTS sessions (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER     NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    token_hash  CHAR(64)    NOT NULL UNIQUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_sessions_user_id ON sessions (user_id);

INSERT INTO product (name, description, price_cents) VALUES
    ('Футболка Python', 'Мягкая хлопковая футболка', 1999),
    ('Кружка FastAPI', 'Керамическая кружка, 350 мл', 1250),
    ('Курс по Stripe', 'Доступ к учебным материалам', 4900),
    ('Худи «Hello, World»', 'Тёплое худи с вышивкой на груди', 5900),
    ('Толстовка Linux', 'Свободный крой, капюшон со шнурками', 5400),
    ('Футболка Git Commit', 'Принт с историей коммитов', 1899),
    ('Футболка Docker', 'Хлопок, принт с контейнером', 1999),
    ('Кепка Open Source', 'Регулируемый ремешок', 1500),
    ('Носки Debug', 'Яркие носки с принтом жуков', 799),
    ('Рюкзак Dev', 'Отделение для ноутбука 15 дюймов', 6900),
    ('Сумка для ноутбука', 'Водоотталкивающая ткань, 13-15 дюймов', 4500),
    ('Блокнот Algorithms', '120 листов в клетку', 650),
    ('Скетчбук для схем', 'Плотная бумага, точечная разметка', 890),
    ('Набор стикеров Python', '50 виниловых стикеров', 450),
    ('Набор стикеров DevOps', '30 стикеров для ноутбука', 400),
    ('Коврик для мыши XXL', 'Размер 90 на 40 см', 1800),
    ('Коврик Vim', 'Принт с горячими клавишами', 1200),
    ('Механическая клавиатура', 'Переключатели красные, раскладка 87 клавиш', 8900),
    ('Мышь беспроводная', 'Тихие клики, до 12 месяцев работы от батарейки', 2300),
    ('Подставка для ноутбука', 'Алюминий, регулировка угла', 3200),
    ('USB-хаб 4 порта', 'USB 3.0, кабель 30 см', 1600),
    ('Веб-камера Full HD', 'Встроенный микрофон, шторка', 3900),
    ('Наушники закрытого типа', 'Шумоизоляция, складная конструкция', 5200),
    ('Лампа настольная LED', 'Три режима света, регулировка яркости', 2700),
    ('Термос 500 мл', 'Сталь, держит тепло до 12 часов', 1950),
    ('Бутылка для воды', 'Тритан, 750 мл', 900),
    ('Чашка Espresso', 'Фарфор, 90 мл', 700),
    ('Кружка-хамелеон «Ошибка 404»', 'Надпись проявляется от горячего', 1450),
    ('Книга «Чистый код»', 'Мягкая обложка', 3100),
    ('Книга «Паттерны проектирования»', 'Твёрдый переплёт', 3600),
    ('Курс по FastAPI', 'Видеоуроки и практика', 3900),
    ('Курс по PostgreSQL', 'Индексы, транзакции, оптимизация запросов', 4200),
    ('Курс по Docker', 'Контейнеры и Compose с нуля', 3700),
    ('Курс по LLM-интеграциям', 'Claude API, инструменты и мониторинг', 5900),
    ('Плед для разработчика', 'Флис, 130 на 160 см', 2400),
    ('Мягкая игрушка Питон', 'Змея, 40 см', 1100),
    ('Кубик Рубика 3x3', 'Скоростной, без наклеек', 850),
    ('Органайзер для проводов', 'Силиконовый, 5 слотов', 500),
    ('Подарочный сертификат', 'Номинал 50 USD', 5000)
ON CONFLICT (name) DO NOTHING;

-- ---------------------------------------------------------------------------
-- Категории товаров. Блок идемпотентен: его можно выполнять на уже существующей базе.
-- ---------------------------------------------------------------------------
ALTER TABLE product ADD COLUMN IF NOT EXISTS category VARCHAR(50) NOT NULL DEFAULT 'Прочее';
CREATE INDEX IF NOT EXISTS ix_product_category ON product (category);

-- Категории учебных товаров. Условие category = 'Прочее' не даёт затереть категорию, которую уже поменяли вручную.
UPDATE product AS p SET category = v.category
FROM (VALUES
    ('Футболка Python', 'Одежда'),
    ('Худи «Hello, World»', 'Одежда'),
    ('Толстовка Linux', 'Одежда'),
    ('Футболка Git Commit', 'Одежда'),
    ('Футболка Docker', 'Одежда'),
    ('Кепка Open Source', 'Одежда'),
    ('Носки Debug', 'Одежда'),
    ('Рюкзак Dev', 'Аксессуары'),
    ('Сумка для ноутбука', 'Аксессуары'),
    ('Термос 500 мл', 'Аксессуары'),
    ('Бутылка для воды', 'Аксессуары'),
    ('Блокнот Algorithms', 'Канцелярия'),
    ('Скетчбук для схем', 'Канцелярия'),
    ('Набор стикеров Python', 'Канцелярия'),
    ('Набор стикеров DevOps', 'Канцелярия'),
    ('Коврик для мыши XXL', 'Электроника'),
    ('Коврик Vim', 'Электроника'),
    ('Механическая клавиатура', 'Электроника'),
    ('Мышь беспроводная', 'Электроника'),
    ('Подставка для ноутбука', 'Электроника'),
    ('USB-хаб 4 порта', 'Электроника'),
    ('Веб-камера Full HD', 'Электроника'),
    ('Наушники закрытого типа', 'Электроника'),
    ('Лампа настольная LED', 'Электроника'),
    ('Курс по Stripe', 'Книги и курсы'),
    ('Книга «Чистый код»', 'Книги и курсы'),
    ('Книга «Паттерны проектирования»', 'Книги и курсы'),
    ('Курс по FastAPI', 'Книги и курсы'),
    ('Курс по PostgreSQL', 'Книги и курсы'),
    ('Курс по Docker', 'Книги и курсы'),
    ('Курс по LLM-интеграциям', 'Книги и курсы'),
    ('Чашка Espresso', 'Дом и подарки'),
    ('Кружка FastAPI', 'Дом и подарки'),
    ('Кружка-хамелеон «Ошибка 404»', 'Дом и подарки'),
    ('Плед для разработчика', 'Дом и подарки'),
    ('Мягкая игрушка Питон', 'Дом и подарки'),
    ('Кубик Рубика 3x3', 'Дом и подарки'),
    ('Органайзер для проводов', 'Дом и подарки'),
    ('Подарочный сертификат', 'Дом и подарки')
) AS v (name, category)
WHERE p.name = v.name AND p.category = 'Прочее';

-- ---------------------------------------------------------------------------
-- Чат-ассистент: диалоги и сообщения. Блок идемпотентен.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS conversations (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER     NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_conversations_user_id ON conversations (user_id);

-- content хранит сообщение в формате Anthropic API как есть (строка или список блоков:
-- text, tool_use, tool_result). Так историю можно без потерь отправить модели в следующем ходе.
-- run_id: id трейса в LangSmith (нужен, чтобы привязать оценку 👍/👎 к конкретному ответу).
CREATE TABLE IF NOT EXISTS chat_messages (
    id               SERIAL PRIMARY KEY,
    conversation_id  INTEGER     NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
    role             VARCHAR(10) NOT NULL CHECK (role IN ('user', 'assistant')),
    content          JSONB       NOT NULL,
    run_id           UUID,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_chat_messages_conversation_id ON chat_messages (conversation_id, id);
CREATE INDEX IF NOT EXISTS ix_chat_messages_run_id ON chat_messages (run_id) WHERE run_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- Расход LLM по дням: нужен для дневных бюджетов чата (на пользователя и на магазин). Блок идемпотентен.
-- units: «условные токены» (вход + кеш + выход с весами, см. app/services/budget.py), turns: число ходов.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS llm_usage (
    day      DATE    NOT NULL DEFAULT current_date,
    user_id  INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    units    BIGINT  NOT NULL DEFAULT 0,
    turns    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, user_id)
);
