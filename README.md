# Учебный магазин: FastAPI + Postgres + Stripe + Odoo + Claude

Интернет-магазин: каталог, корзина, оплата картой (Stripe, тестовый режим), оптовые заявки в CRM Odoo, чат-ассистент на Claude.

## Из чего состоит система

| Компонент | Что делает | Подробно |
|---|---|---|
| **api** (FastAPI) | Сайт, HTTP API, авторизация, корзина, заказы | `app/` |
| **Postgres** (`db`) | Главное хранилище: пользователи, товары, заказы, чат, заявки | [docs/postgres.md](docs/postgres.md) |
| **Redis** (`redis`) | Лимиты запросов и состояние чата, общее для всех копий api | [docs/redis.md](docs/redis.md) |
| **Stripe** (+ контейнер `stripe`) | Оплата картой, вебхуки о статусе платежа | [docs/stripe.md](docs/stripe.md) |
| **Celery** (`worker`, `beat`, `redis-broker`) | Фоновая отправка оптовых заявок в Odoo с повторами | [docs/wholesale.md](docs/wholesale.md) |
| **Odoo** (`odoo`, `odoo-db`, `odoo-init`) | CRM: контакты, сделки, предложения | [docs/odoo.md](docs/odoo.md) |
| **LLM** (Claude + LangSmith) | Чат-ассистент и черновики описаний товаров | [docs/llm.md](docs/llm.md) |
| **Evals** | Оценка качества ассистента по набору вопросов | [docs/evals.md](docs/evals.md) |

## Структура

```
app/
├── main.py            приложение, middleware безопасности
├── core/              только подключения и настройки: config, database, security, redis_state
├── models/, schemas/  таблицы БД и формы запросов/ответов
├── api/               HTTP-эндпоинты (тонкий слой) + deps.py (текущий пользователь, админ)
├── services/          бизнес-логика: checkout, wholesale, ratelimit, retention
├── integrations/
│   ├── odoo/          client.py (XML-RPC), crm.py (регистрация, оплата), wholesale.py, setup.py
│   └── stripe/        client.py (запросы к Stripe), events.py (статус заказа по событию)
├── tasks/             Celery: celery_app.py, wholesale.py (тонкие задачи, вызывают сервисы)
├── llm/               client.py (Anthropic), tools.py (инструменты ассистента), tracing.py
└── chat/              service.py (цикл ассистента), state.py (Redis), guard.py, budget.py
alembic/               миграции БД
db/                    schema.sql (база 0001), init/ (роль рантайма)
static/                фронтенд (pages, css, js)
evals/                 проверка качества ассистента
tests/                 тесты по папкам, зеркалят app/ (+ characterization/ — контрактный тест)
docs/                  отчёты по компонентам
docker-compose.yml, Dockerfile, requirements*.txt, .env.example
```
Зависимости идут сверху вниз: `api` → `services`/`chat`/`llm` → `integrations` → `models`; `tasks` вызывают сервисы; `core` от остальных не зависит.

**Модули Odoo:** своих в репозитории нет. Стандартные (`crm, contacts, sale_management, sale_crm`) лежат в образе `odoo:18` (`/usr/lib/python3/dist-packages/odoo/addons`), ставит их `odoo-init` в `docker-compose.yml`. Свой модуль положите в `odoo/addons/` и примонтируйте как `/mnt/extra-addons`, см. [docs/odoo.md](docs/odoo.md#где-лежат-модули-odoo).

## Быстрый старт

```bash
cp .env.example .env     # заполнить (ниже)
docker compose up --build
```
В `.env` обязательно: `POSTGRES_PASSWORD`, `APP_DB_PASSWORD`, `REDIS_PASSWORD` (`openssl rand -hex 16`), `STRIPE_SECRET_KEY` (`sk_test_…`), `STRIPE_WEBHOOK_SECRET` (`whsec_…` покажет `docker compose logs stripe`), `ODOO_DB_PASSWORD`, `ODOO_ADMIN_PASSWORD`. Для чата: `ANTHROPIC_API_KEY`. Пустой `ODOO_URL` выключает Odoo.

| Куда | Адрес |
|---|---|
| Магазин, Swagger | http://localhost:8000 (порт `API_PORT`), `/docs` |
| Odoo | http://localhost:8069 (логин `admin`) |

Порты Postgres и Redis наружу закрыты; как подключиться — в [postgres.md](docs/postgres.md) и [redis.md](docs/redis.md).

## Частые команды
```bash
docker compose up -d                       # применить изменения .env
docker compose logs -f api worker beat     # логи
docker compose run --rm migrate            # миграции (откат: … alembic downgrade -1)
docker compose exec api python -m app.integrations.odoo.setup   # воронка Odoo
docker compose down -v                     # полный сброс данных (осторожно)
```
Администратор: `UPDATE users SET is_admin = true WHERE email = '…';`

## Безопасность (кратко)
Пароли argon2id; в БД только хеш токена сессии; cookie `HttpOnly`, `SameSite=Strict`, проверка `Origin`; лимиты на вход/регистрацию/чат/форму опта (Redis); цены и `user_id` всегда берутся на сервере; приложение работает ролью БД без прав менять схему; контейнеры non-root, `read_only`; в Stripe только тестовые ключи. Без подтверждения email и сброса пароля (учебная версия); за прокси лимит по IP видит адрес прокси.

## Тесты
```bash
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql+psycopg://…/shop_test pytest     # имя базы обязано кончаться на _test
```
Нужна отдельная пустая Postgres-база: рабочую тесты не трогают. Odoo, Stripe и модель подменены. `tests/characterization/contract.json` (API, имена задач Celery, env, таблицы) обновляется только осознанно: `UPDATE_CONTRACT=1 pytest tests/characterization`.
