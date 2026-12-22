# Postgres

**Зачем:** главное хранилище магазина: пользователи, сессии, товары, заказы, диалоги чата, оптовые заявки. Всё, что нельзя терять.

| Контейнер | Для чего |
|---|---|
| `db` | База магазина `stripe_shop`. Порт наружу закрыт |
| `migrate` | Одноразово накатывает Alembic-миграции от владельца `stripe_app` и завершается |
| `odoo-db` | Отдельный Postgres только для Odoo (пользователь `odoo`). Магазин в неё не ходит |

Две роли: `stripe_app` (владелец, меняет схему, только для миграций) и `stripe_runtime` (под ней работает `api`/`worker`: только SELECT/INSERT/UPDATE/DELETE). Пароли: `POSTGRES_PASSWORD`, `APP_DB_PASSWORD`.

Схема меняется **только миграциями** в `alembic/versions/` (`db/schema.sql` — замороженная база 0001).

## Как подключиться
```bash
docker compose exec db psql -U stripe_app stripe_shop       # владелец
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
docker compose run --rm migrate                             # накатить миграции
docker compose run --rm migrate alembic downgrade -1        # откатить одну
docker compose down -v                                      # СБРОС базы (удаляет данные)
```
Тесты используют отдельную одноразовую базу (`TEST_DATABASE_URL`, имя обязано кончаться на `_test`), рабочую они не трогают.
